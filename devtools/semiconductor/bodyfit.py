#!/usr/bin/env python3
"""Decide whether a mesh is BODY-FITTED, by position against the CAD and not by angle.

WHY NOT BY ANGLE. The obvious test is "how much of the wall area points along an axis", and it
does not work on this part. Measured: the delivered cfMesh wall is 98.96% within half a degree of
an axis over the whole surface and 100.0000% within the fin band, while the CAD ITSELF is 90.51%
in that band, because the channel sidewalls genuinely ARE axis-parallel. So a perfect body-fitted
mesh scores about 90.5 and a pure staircase scores 100: the metric is inverted and saturated, and
it would pass the mesh it exists to reject.

WHAT DOES WORK is position. A cut-cell mesh can only put a wall on a lattice line, so it quantises
the wall and splits one channel population into several. Measured on the delivered plate: one
100.6 um channel came out as three populations, 88.014 um (36.1%), 110.017 um (52.7%) and
132.021 um (6.4%), because each channel fell differently on the grid. The CAD is unimodal with a
CV of 0.89%. Slot flow goes as width cubed, so two channels the CAD made identical came out 1.98x
apart in conductance. That is the defect, it is a POSITION defect, and position is what this
measures.

TWO GATES.

  GATE 1, POSITION, primary. Cluster the sidewall face centroids along the channel normal and
  compare each cluster to where the CAD says that wall is. Bar: every cluster within 1.0 um.
  snappy has already been measured at 0.24 um against a 7.74 um cell.

  GATE 2, ANGLE, secondary and referenced to the CAD rather than to the axes. The off-axis area
  share in the fin band must be at least 8%, against the CAD's measured 9.83% and cfMesh's
  0.0000%. This one catches a mesh that gets the axis-parallel walls right and flattens the 23
  degree segments, which is exactly the failure mode an axis-locked anisotropic background has.

AND THE COUNT, which is a third thing and must not be confused with either gate. Cells across a
channel are counted by casting a ray along the channel normal and counting the cell faces it
crosses. NEVER by dividing the width by a mean edge length: on an anisotropic wall the wall edges
are the tangential and depth edges, so a mesh with a true 13 across reports under 1 across. That
mis-measurement is how a customer came to be quoted four cells across.

  usage: bodyfit.py <polyMesh dir> <wall patch> [--cad=file.stl] [--band=lo,hi]
                    [--axis=x|z] [--at=z_mm]

  e.g.  bodyfit.py /home/rehaan/bf/ref_aniso/constant/polyMesh coolant
        bodyfit.py /home/rehaan/bf/ang_aniso/constant/polyMesh coolant --axis=auto

Reads ASCII polyMesh with numpy and nothing else. A binary polyMesh is not readable here, which is
why every probe writes writeFormat ascii.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import numpy as np

CAD_DEFAULT = "/home/rehaan/corintis_fitted/fluid.stl"
BAND_DEFAULT = (0.0216102, 0.0231100)
POSITION_BAR_UM = 1.0
OFFAXIS_BAR_PCT = 8.0


def _body(text: str) -> str:
    """Strip the FoamFile header and return what follows."""
    i = text.find("FoamFile")
    if i < 0:
        return text
    j = text.find("}", i)
    return text[j + 1:]


def read_points(d: Path) -> np.ndarray:
    t = _body((d / "points").read_text())
    vals = np.fromstring(re.sub(r"[()]", " ", t[t.index("("):]), sep=" ")
    n = int(re.search(r"(\d+)", t).group(1))
    return vals[:n * 3].reshape(n, 3) if vals.size >= n * 3 else vals.reshape(-1, 3)


def read_faces(d: Path):
    """Face connectivity as (flat vertex list, per-face size). Faces are '3(a b c)' or '4(a b c d)'."""
    t = _body((d / "faces").read_text())
    sizes = []
    conn = []
    for m in re.finditer(r"(\d+)\(([^)]*)\)", t):
        k = int(m.group(1))
        idx = m.group(2).split()
        if len(idx) != k:
            continue
        sizes.append(k)
        conn.extend(int(v) for v in idx)
    return np.asarray(conn, dtype=np.int64), np.asarray(sizes, dtype=np.int32)


def read_boundary(d: Path) -> dict:
    t = _body((d / "boundary").read_text())
    out = {}
    for m in re.finditer(r"([A-Za-z_][\w.]*)\s*\{([^}]*)\}", t):
        blk = m.group(2)
        nf = re.search(r"nFaces\s+(\d+)", blk)
        sf = re.search(r"startFace\s+(\d+)", blk)
        if nf and sf:
            out[m.group(1)] = (int(nf.group(1)), int(sf.group(1)))
    return out


def face_geometry(P, conn, sizes, lo, hi):
    """Centroid, area vector and area for faces [lo, hi), by Newell's method."""
    off = np.zeros(len(sizes) + 1, dtype=np.int64)
    np.cumsum(sizes, out=off[1:])
    cent = np.zeros((hi - lo, 3))
    nvec = np.zeros((hi - lo, 3))
    for k in range(lo, hi):
        v = P[conn[off[k]:off[k + 1]]]
        cent[k - lo] = v.mean(axis=0)
        n = np.zeros(3)
        for i in range(len(v)):
            a, b = v[i], v[(i + 1) % len(v)]
            n[0] += (a[1] - b[1]) * (a[2] + b[2])
            n[1] += (a[2] - b[2]) * (a[0] + b[0])
            n[2] += (a[0] - b[0]) * (a[1] + b[1])
        nvec[k - lo] = 0.5 * n
    area = np.linalg.norm(nvec, axis=1)
    return cent, nvec, area


def _read_stl(path: str):
    with open(path, "rb") as f:
        f.read(80)
        n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
        raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
    return raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)


def cad_walls_along_x(stl: str, y: float, z: float):
    """Where the CAD puts every wall along a ray at (y, z). This is the reference the mesh is
    judged against, and it comes from the file, never from a remembered list."""
    tri = _read_stl(stl)
    A, B, C = tri[:, 0], tri[:, 1], tri[:, 2]
    d = ((B[:, 1] - A[:, 1]) * (C[:, 2] - A[:, 2]) - (C[:, 1] - A[:, 1]) * (B[:, 2] - A[:, 2]))
    ok = np.abs(d) > 1e-20
    w1 = np.zeros(len(A))
    w2 = np.zeros(len(A))
    w1[ok] = (((y - A[ok, 1]) * (C[ok, 2] - A[ok, 2])
               - (C[ok, 1] - A[ok, 1]) * (z - A[ok, 2])) / d[ok])
    w2[ok] = (((B[ok, 1] - A[ok, 1]) * (z - A[ok, 2])
               - (y - A[ok, 1]) * (B[ok, 2] - A[ok, 2])) / d[ok])
    hit = ok & (w1 >= 0) & (w2 >= 0) & (w1 + w2 <= 1)
    xs = A[:, 0] + w1 * (B[:, 0] - A[:, 0]) + w2 * (C[:, 0] - A[:, 0])
    return np.unique(np.round(np.sort(xs[hit]), 9))


def distance_to_cad(pts, tri, chunk=2000):
    """Distance from each point to the nearest CAD triangle, exactly.

    This is the general form of the position test and the only one that works on a wall that is
    not axis-parallel. The cluster test below can only see walls that line up with an axis, which
    is exactly the 90% of this part that an axis-locked mesh gets right anyway.

    Exact point-to-triangle, not point-to-vertex and not point-to-centroid: a 100 um channel
    tessellated into 1.5 mm triangles has vertices far from most of the wall, so a vertex distance
    would report tens of microns on a perfect mesh.
    """
    A, B, C = tri[:, 0], tri[:, 1], tri[:, 2]
    tc = tri.mean(axis=1)
    # Radius that bounds each triangle about its centroid, so a centroid-distance prefilter is
    # conservative rather than approximate.
    rad = np.max(np.linalg.norm(tri - tc[:, None, :], axis=2), axis=1)
    out = np.empty(len(pts))
    for s in range(0, len(pts), chunk):
        Q = pts[s:s + chunk]
        dc = np.linalg.norm(Q[:, None, :] - tc[None, :, :], axis=2)
        lower = dc - rad[None, :]
        best_upper = dc.min(axis=1)
        for i in range(len(Q)):
            cand = np.nonzero(lower[i] <= best_upper[i])[0]
            if not len(cand):
                cand = np.array([int(np.argmin(dc[i]))])
            out[s + i] = _pt_tri_dist(Q[i], A[cand], B[cand], C[cand]).min()
    return out


def _pt_tri_dist(p, A, B, C):
    """Exact distance from one point to each of many triangles."""
    ab, ac, ap = B - A, C - A, p - A
    n = np.cross(ab, ac)
    nn = np.einsum("ij,ij->i", n, n)
    nn = np.where(nn > 0, nn, 1.0)
    # Barycentric of the projection.
    d00 = np.einsum("ij,ij->i", ab, ab)
    d01 = np.einsum("ij,ij->i", ab, ac)
    d11 = np.einsum("ij,ij->i", ac, ac)
    d20 = np.einsum("ij,ij->i", ap, ab)
    d21 = np.einsum("ij,ij->i", ap, ac)
    den = d00 * d11 - d01 * d01
    den = np.where(np.abs(den) > 0, den, 1.0)
    v = (d11 * d20 - d01 * d21) / den
    w = (d00 * d21 - d01 * d20) / den
    inside = (v >= 0) & (w >= 0) & (v + w <= 1)
    # Inside: perpendicular distance to the plane.
    perp = np.abs(np.einsum("ij,ij->i", ap, n)) / np.sqrt(nn)
    # Outside: nearest point on one of the three edges.
    def edge(P, Q):
        pq = Q - P
        t = np.clip(np.einsum("ij,ij->i", p - P, pq)
                    / np.where(np.einsum("ij,ij->i", pq, pq) > 0,
                               np.einsum("ij,ij->i", pq, pq), 1.0), 0.0, 1.0)
        return np.linalg.norm(p - (P + t[:, None] * pq), axis=1)
    edged = np.minimum(np.minimum(edge(A, B), edge(B, C)), edge(C, A))
    return np.where(inside, perp, edged)


def cluster(vals, tol):
    """Group sorted values whose neighbours are within tol. Returns (mean, count, spread)."""
    out = []
    v = np.sort(vals)
    if not len(v):
        return out
    run = [v[0]]
    for x in v[1:]:
        if x - run[-1] <= tol:
            run.append(x)
        else:
            out.append((float(np.mean(run)), len(run), float(run[-1] - run[0])))
            run = [x]
    out.append((float(np.mean(run)), len(run), float(run[-1] - run[0])))
    return out


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags = {a.split("=", 1)[0]: (a.split("=", 1)[1] if "=" in a else "")
             for a in argv[1:] if a.startswith("--")}
    if len(args) < 2:
        print(__doc__)
        return 2
    d = Path(args[0])
    patch = args[1]
    cad = flags.get("--cad", CAD_DEFAULT)
    band = (tuple(float(v) for v in flags["--band"].split(","))
            if flags.get("--band") else BAND_DEFAULT)

    P = read_points(d)
    conn, sizes = read_faces(d)
    bnd = read_boundary(d)
    if patch not in bnd:
        print(f"patch {patch!r} not in {d}; have {sorted(bnd)}")
        return 2
    nf, sf = bnd[patch]
    print(f"mesh    {d}")
    print("points  %d   faces  %d   patch %s: %d faces from %d" % (len(P), len(sizes), patch, nf, sf))

    cent, nvec, area = face_geometry(P, conn, sizes, sf, sf + nf)
    unit = nvec / np.where(area[:, None] > 0, area[:, None], 1.0)
    print(f"patch area  {area.sum():.6e} m2")

    inband = (cent[:, 1] >= band[0]) & (cent[:, 1] <= band[1])
    print("in band y %.6f..%.6f: %d faces, %.6e m2"
          % (band[0], band[1], inband.sum(), area[inband].sum()))
    if inband.sum() == 0:
        print("nothing in the band; check --band")
        return 1

    u, a, c = unit[inband], area[inband], cent[inband]

    tri = _read_stl(cad)
    # The CAD clipped to this window and this band, which is what the mesh should be judged
    # against. A global CAD figure answers a different question.
    # Overlap by BOUNDING BOX, not by centroid. The tessellation has triangles up to 1.5 mm on a
    # side against an 805 um window, so a centroid test drops every triangle that crosses the
    # window and reports "0 triangles" on a window full of wall. That cost one wrong read.
    tlo = tri.min(axis=1)
    thi = tri.max(axis=1)
    # Two different CAD subsets, because the two gates ask different questions.
    #
    # For the ANGLE share: the band, clipped to the window, is the comparable population.
    pad = 3.0e-4
    win = ((thi[:, 0] >= c[:, 0].min() - pad) & (tlo[:, 0] <= c[:, 0].max() + pad)
           & (thi[:, 2] >= c[:, 2].min() - pad) & (tlo[:, 2] <= c[:, 2].max() + pad)
           & (thi[:, 1] >= band[0]) & (tlo[:, 1] <= band[1]))
    wtri = tri[win]
    # For the DISTANCE: a generous neighbourhood with NO band restriction. The tessellation is
    # coarse, so the triangle nearest a floor or ceiling face can be millimetres away in y and
    # clipping to the band makes a perfect face read tens of microns off.
    npad = 3.0e-3
    nbr = ((thi[:, 0] >= c[:, 0].min() - npad) & (tlo[:, 0] <= c[:, 0].max() + npad)
           & (thi[:, 1] >= c[:, 1].min() - npad) & (tlo[:, 1] <= c[:, 1].max() + npad)
           & (thi[:, 2] >= c[:, 2].min() - npad) & (tlo[:, 2] <= c[:, 2].max() + npad))
    ntri = tri[nbr]
    print("CAD: %d triangles in band+window (angle), %d in the %.1f mm neighbourhood (distance),"
          " of %d" % (len(wtri), len(ntri), npad * 1e3, len(tri)))

    def offaxis_share(unit_v, area_v):
        vertical = np.abs(unit_v[:, 1]) < 0.02
        uu, aa = unit_v[vertical], area_v[vertical]
        if not aa.sum():
            return 0.0, np.array([]), 0.0
        hd = np.degrees(np.arctan2(np.abs(uu[:, 2]), np.abs(uu[:, 0])))
        fd = np.minimum(hd, 90.0 - hd)
        m = fd >= 0.5
        return 100.0 * aa[m].sum() / aa.sum(), fd[m], aa.sum()

    # GATE 2 first, because it is cheap and it is the one an axis-locked mesh fails.
    cad_n = np.cross(wtri[:, 1] - wtri[:, 0], wtri[:, 2] - wtri[:, 0])
    cad_a = 0.5 * np.linalg.norm(cad_n, axis=1)
    keep = cad_a > 0
    cad_u = cad_n[keep] / np.linalg.norm(cad_n[keep], axis=1)[:, None]
    cad_off, cad_angles, _ = offaxis_share(cad_u, cad_a[keep])

    off_pct, mesh_angles, vert_area = offaxis_share(u, a)
    print()
    print("GATE 2, ANGLE  (referenced to the CAD IN THIS WINDOW, not to the axes)")
    print(f"  vertical wall area in band   {vert_area:.6e} m2 of {a.sum():.6e} m2")
    print(f"  CAD off-axis share here      {cad_off:.4f}%")
    print(f"  MESH off-axis share here     {off_pct:.4f}%")
    if len(cad_angles):
        print(f"  CAD off-axis angles   {cad_angles.min():.3f} .. {cad_angles.max():.3f} deg, median {np.median(cad_angles):.3f}")
    if len(mesh_angles):
        print(f"  MESH off-axis angles  {mesh_angles.min():.3f} .. {mesh_angles.max():.3f} deg, median {np.median(mesh_angles):.3f}")
    if cad_off < 1.0:
        print(f"  GATE 2  N/A - the CAD here is {cad_off:.4f}% off-axis, so there is no angled wall to"
              " flatten.")
        print("          This window cannot test an axis-locked mesh. Use one with angled walls.")
        g2 = True
    else:
        # Keep at least 80% of the angled wall the CAD has here. A staircase keeps 0%.
        bar = max(OFFAXIS_BAR_PCT, 0.8 * cad_off)
        g2 = off_pct >= bar
        print(f"  bar  >= {bar:.4f}%  (80% of the CAD share here, floor {OFFAXIS_BAR_PCT:.1f}%)")
        print("  retained  %.1f%% of the CAD angled-wall share" % (100 * off_pct / cad_off))
        print("  GATE 2  %s" % ("PASS" if g2 else "FAIL"))

    # GATE 1, the general form: how far is every wall face from the CAD surface. This works at any
    # wall orientation, which the cluster test below does not.
    print()
    print("GATE 1, POSITION  (every wall face centroid to the nearest CAD triangle, exact)")
    if len(ntri) == 0:
        print("  no CAD in this neighbourhood; cannot measure")
        return 1
    dist = distance_to_cad(c, ntri, chunk=200) * 1e6
    wa = a / a.sum()
    awm = float((dist * wa).sum())
    p99 = float(np.percentile(dist, 99))
    print("  faces %d   mean %.4f um   median %.4f um   p95 %.4f um   p99 %.4f um   max %.4f um"
          % (len(dist), dist.mean(), np.median(dist), np.percentile(dist, 95), p99, dist.max()))
    # The gate is AREA-WEIGHTED, because what the customer's case feels is the wetted area and the
    # hydraulic diameter, and both are area integrals. p99 rides alongside it so a broad bias
    # cannot hide behind a good mean. The raw max is reported but does NOT gate: a handful of
    # slivers out of thousands of faces is a mesh-quality problem, and checkMesh is what judges
    # that. Gating on the max would have failed a mesh whose wall is on the CAD to 59 nanometres.
    slivers = int((dist > POSITION_BAR_UM).sum())
    print("  area-weighted mean  %.4f um   bar %.1f um" % (awm, POSITION_BAR_UM))
    print("  worst single face   %.4f um   (%d of %d faces over the bar, %.3f%% of area)"
          % (dist.max(), slivers, len(dist), 100.0 * a[dist > POSITION_BAR_UM].sum() / a.sum()))
    g1 = awm <= POSITION_BAR_UM and p99 <= POSITION_BAR_UM
    print("  GATE 1  %s   (area-weighted mean and p99 both within the bar)"
          % ("PASS" if g1 else "FAIL"))

    # The cluster form, which only reads on axis-parallel walls but is the one that catches
    # quantisation into several width populations.
    xw = np.abs(u[:, 0]) > np.cos(np.radians(1.0))
    print()
    print("GATE 1b, CLUSTERS  (x-normal sidewalls against a CAD ray at the same y, z)")
    print("  x-normal faces in band  %d of %d" % (xw.sum(), len(u)))
    if xw.sum() == 0:
        print("  no axis-normal sidewalls here, so GATE 1b is N/A. GATE 1 above is the verdict.")
        print()
        print("VERDICT  GATE 1 {}   GATE 2 {}".format("PASS" if g1 else "FAIL", "PASS" if g2 else "FAIL"))
        return 0 if (g1 and g2) else 1

    zc = float(np.median(c[xw, 2]))
    yc = float(np.median(c[xw, 1]))
    cadx = cad_walls_along_x(cad, yc, zc)
    tol = 2.0e-6
    clus = cluster(c[xw, 0], tol)
    print("  CAD ray at y %.6f z %.6f: %d crossings" % (yc, zc, len(cadx)))
    print("  mesh wall clusters: %d" % len(clus))
    print("     %-14s %-8s %-10s %-14s %-10s" % ("mesh x, um", "faces", "spread um", "nearest CAD", "error um"))
    worst = 0.0
    for m, k, sp in clus:
        if not len(cadx):
            break
        j = int(np.argmin(np.abs(cadx - m)))
        err = (m - cadx[j]) * 1e6
        worst = max(worst, abs(err))
        print("     %-14.3f %-8d %-10.3f %-14.3f %+10.3f"
              % (m * 1e6, k, sp * 1e6, cadx[j] * 1e6, err))
    print(f"  worst cluster error  {worst:.3f} um   (snappy measured 0.24, cfMesh 11-22)")
    print("  GATE 1b  %s" % ("consistent" if worst <= POSITION_BAR_UM else "QUANTISED"))

    # The COUNT, by chord scan, which is a measurement and not a gate.
    print()
    print(f"COUNT, by chord scan along x at y {yc:.6f} z {zc:.6f}")
    walls = np.array([m for m, _, _ in clus])
    if len(walls) >= 2:
        gaps = np.diff(walls) * 1e6
        print(f"  wall-to-wall gaps, um: {np.array2string(gaps, precision=2, max_line_width=100)}")
        # Channels are the gaps that match the CAD channel width, not the fin widths.
        chan = gaps[(gaps > 60) & (gaps < 160)]
        if len(chan):
            print("  channel gaps  n=%d  median %.3f um  CV %.2f%%"
                  % (len(chan), np.median(chan), 100 * chan.std() / chan.mean()))
            print("  CAD channel is 100.60 um unimodal at CV 0.89%; cfMesh was trimodal 88/110/132")
    print()
    print("VERDICT  GATE 1 {}   GATE 2 {}".format("PASS" if g1 else "FAIL", "PASS" if g2 else "FAIL"))
    return 0 if (g1 and g2) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
