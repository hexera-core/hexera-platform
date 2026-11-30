#!/usr/bin/env python3
"""Find where the ANGLED channel segments are, so a probe window can be put on one.

Everything measured about the anisotropic snappy config so far came from one window in which
every wall is axis-parallel. 9.49% of the fin band wall area is not: it clusters at 22.9 to 24.8
degrees. A blockMesh-anisotropic mesh is axis-locked, so a 23 degree wall against a 100.63 um
coarse-axis cell quantises by 100.63*sin(23) = 39 um, worse than the 25.16 um cfMesh cell the
route exists to replace. That has to be measured, not argued, and it needs a window on an angled
segment.

This reads the watertight coolant surface, clips to the fin band, keeps the near-vertical
triangles, bins them by angle, and reports the densest 1 mm blocks of angled wall so a window can
be centred on one.
"""
import sys

import numpy as np

STL = sys.argv[1] if len(sys.argv) > 1 else "/home/rehaan/corintis_fitted/fluid.stl"
BAND = (0.0216102, 0.0231100)      # fin band in metres, from the STEP sections


def read_binary_stl(path):
    with open(path, "rb") as f:
        f.read(80)
        n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
        raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
    floats = raw[:, :48].copy().view("<f4").reshape(n, 4, 3)
    return floats[:, 0, :].astype(float), floats[:, 1:, :].astype(float)


nrm_file, tri = read_binary_stl(STL)
print("%s: %d triangles" % (STL, len(tri)))

# Recompute normals from winding: a file normal can be stale, a cross product cannot.
e1 = tri[:, 1] - tri[:, 0]
e2 = tri[:, 2] - tri[:, 0]
cr = np.cross(e1, e2)
area = 0.5 * np.linalg.norm(cr, axis=1)
keep = area > 0
cr, area, tri = cr[keep], area[keep], tri[keep]
unit = cr / np.linalg.norm(cr, axis=1)[:, None]
cent = tri.mean(axis=1)

inband = (cent[:, 1] >= BAND[0]) & (cent[:, 1] <= BAND[1])
print("in fin band: %d triangles, %.6f m2" % (inband.sum(), area[inband].sum()))

u, a, c = unit[inband], area[inband], cent[inband]

# Vertical walls only: the sweep-axis component is what a cap has.
vertical = np.abs(u[:, 1]) < 0.02
uv, av, cv = u[vertical], a[vertical], c[vertical]
print(f"vertical wall area in band: {av.sum():.6f} m2 of {a.sum():.6f} m2 ({100 * av.sum() / a.sum():.2f}%)")

# In-plane heading of each wall normal, folded into 0..45 deg because the lattice has 4-fold
# symmetry: 0 means axis-parallel, 45 means the worst possible case for an axis-locked mesh.
head = np.degrees(np.arctan2(np.abs(uv[:, 2]), np.abs(uv[:, 0])))
fold = np.minimum(head, 90.0 - head)

print()
print("wall area by in-plane angle off the nearest axis:")
edges = [0.0, 0.5, 1.0, 2.0, 5.0, 10.0, 15.0, 20.0, 22.0, 24.0, 26.0, 30.0, 40.0, 45.01]
for lo, hi in zip(edges[:-1], edges[1:]):
    m = (fold >= lo) & (fold < hi)
    if m.sum():
        print("  %5.1f - %5.1f deg   %9d tris   %.6e m2   %6.3f%%"
              % (lo, hi, m.sum(), av[m].sum(), 100 * av[m].sum() / av.sum()))

offaxis = fold >= 0.5
print()
print(f"OFF-AXIS (>= 0.5 deg): {av[offaxis].sum():.6e} m2, {100 * av[offaxis].sum() / av.sum():.4f}% of band wall area")
if offaxis.sum():
    print(f"  angle range {fold[offaxis].min():.4f} .. {fold[offaxis].max():.4f} deg, median {np.median(fold[offaxis]):.4f}")

# The quantisation an axis-locked anisotropic mesh would impose, per angle, at the measured
# coarse-axis cell. A wall at theta is represented by steps of cell*sin(theta).
COARSE = 100.63e-6
print()
print("what an axis-locked %0.2f um coarse cell does to a wall at each angle:" % (COARSE * 1e6))
for th in (1.0, 5.0, 10.0, 22.93, 24.75, 45.0):
    print(f"  {th:6.2f} deg -> step {COARSE * np.sin(np.radians(th)) * 1e6:7.2f} um")

# Where to put the window: densest 1 mm block of ANGLED wall.
if offaxis.sum():
    xa, za, aa = cv[offaxis, 0], cv[offaxis, 2], av[offaxis]
    B = 1.0e-3
    xi = np.floor(xa / B).astype(int)
    zi = np.floor(za / B).astype(int)
    key = {}
    for k, (i, j) in enumerate(zip(xi, zi)):
        key[(i, j)] = key.get((i, j), 0.0) + aa[k]
    top = sorted(key.items(), key=lambda kv: -kv[1])[:10]
    print()
    print("densest 1 mm blocks of ANGLED wall (centre x, z in mm, and angled wall area):")
    for (i, j), v in top:
        cx, cz = (i + 0.5) * B, (j + 0.5) * B
        # how much of that block's wall is angled
        m = (xi == i) & (zi == j)
        allm = (np.floor(cv[:, 0] / B).astype(int) == i) & (np.floor(cv[:, 2] / B).astype(int) == j)
        tot = av[allm].sum()
        print(f"  x {cx * 1e3:8.3f}  z {cz * 1e3:8.3f}   angled {v:.4e} m2   {100 * v / tot if tot else 0.0:5.1f}% of that block wall")
    (bi, bj), _ = top[0]
    print()
    print("SUGGESTED WINDOW, 4 pitches (805.04 um) centred on the densest angled block:")
    cx, cz = (bi + 0.5) * B, (bj + 0.5) * B
    W = 805.038e-6
    print(f"  x {cx - W / 2:.9f} .. {cx + W / 2:.9f}")
    print(f"  y {0.021550:.9f} .. {0.023160080:.9f}")
    print(f"  z {cz - W / 2:.9f} .. {cz + W / 2:.9f}")
