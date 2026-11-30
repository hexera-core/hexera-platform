#!/usr/bin/env python3
"""Can ONE anisotropic background cover the whole plate, and what does it cost?

The anisotropic trick is direction-specific: fine across the channel, coarse along it. That works
on a window because every channel in the window runs the same way. Over the whole fin field it
only works if the channels DO mostly run the same way. So measure which axis the band's wall
normals point along, then price the background.
"""
import numpy as np

STL = "/home/rehaan/corintis_fitted/fluid.stl"
BLOCK = "/home/rehaan/clean_stl/clean_block.stl"
BAND = (0.0216102, 0.0231100)
FINE_UM = 7.7408          # across the channel, 13.00 across a 100.63 um channel
COARSE_UM = 100.63        # along the channel
BAND_NY = 14              # through the depth


def read_stl(path):
    with open(path, "rb") as f:
        f.read(80)
        n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
        raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
    return raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)


tri = read_stl(STL)
cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
area = 0.5 * np.linalg.norm(cr, axis=1)
keep = area > 0
tri, cr, area = tri[keep], cr[keep], area[keep]
u = cr / np.linalg.norm(cr, axis=1)[:, None]
cent = tri.mean(axis=1)

band = (cent[:, 1] >= BAND[0]) & (cent[:, 1] <= BAND[1])
u, a, c = u[band], area[band], cent[band]
vert = np.abs(u[:, 1]) < 0.02
uv, av, cv = u[vert], a[vert], c[vert]

print("fin band vertical wall area: %.6e m2 over %d triangles" % (av.sum(), vert.sum()))
print()

# Which axis does each wall normal point along? x-normal means the channel runs along z.
xn = np.abs(uv[:, 0]) > np.cos(np.radians(0.5))
zn = np.abs(uv[:, 2]) > np.cos(np.radians(0.5))
off = ~(xn | zn)
print("wall area by normal direction:")
for name, m in (("x-normal (channel runs along Z)", xn),
                ("z-normal (channel runs along X)", zn),
                ("off-axis", off)):
    print("  %-34s %9.4f%%   %.6e m2   %7d tris"
          % (name, 100 * av[m].sum() / av.sum(), av[m].sum(), m.sum()))

print()
print("So ONE anisotropic background %s." % (
    "WORKS: nearly every channel runs the same way"
    if av[xn].sum() / av.sum() > 0.8 or av[zn].sum() / av.sum() > 0.8
    else "DOES NOT WORK: the channels run both ways and a fine X is a coarse Z somewhere else"))

# Where are the z-normal walls? If they are only at the manifold, the fin field is still uniform.
if zn.sum():
    print()
    print(f"z-normal wall centroids: x {cv[zn, 0].min() * 1e3:.2f}..{cv[zn, 0].max() * 1e3:.2f} mm  z {cv[zn, 2].min() * 1e3:.2f}..{cv[zn, 2].max() * 1e3:.2f} mm")
if off.sum():
    print(f"off-axis wall centroids: x {cv[off, 0].min() * 1e3:.2f}..{cv[off, 0].max() * 1e3:.2f} mm  z {cv[off, 2].min() * 1e3:.2f}..{cv[off, 2].max() * 1e3:.2f} mm")

# ------------------------------------------------------------------ the price ---
blk = read_stl(BLOCK)
lo, hi = blk.reshape(-1, 3).min(axis=0), blk.reshape(-1, 3).max(axis=0)
print()
print(f"plate block  {(hi[0] - lo[0]) * 1e3:.3f} x {(hi[1] - lo[1]) * 1e3:.3f} x {(hi[2] - lo[2]) * 1e3:.3f} mm, y {lo[1] * 1e3:.4f}..{hi[1] * 1e3:.4f} mm")

fine, coarse = FINE_UM * 1e-6, COARSE_UM * 1e-6
band_h = BAND[1] - BAND[0]

print()
print("A: one background over the WHOLE plate at the band's own cell")
nx = round((hi[0] - lo[0]) / fine)
nz = round((hi[2] - lo[2]) / coarse)
ny_all = round((hi[1] - lo[1]) / (band_h / BAND_NY))
print("  %d x %d x %d = %.3e cells   -- the whole plate, including %.1f mm of plain metal"
      % (nx, ny_all, nz, nx * ny_all * nz, (hi[1] - lo[1] - band_h) * 1e3))

print()
print("B: fine only in the BAND, coarse elsewhere in y (one background, graded y)")
# the band at BAND_NY cells, everything else at a cell the metal can afford
for metal_um in (200.0, 400.0, 800.0):
    ny_metal = max(1, round((hi[1] - lo[1] - band_h) / (metal_um * 1e-6)))
    cells = nx * nz * (BAND_NY + ny_metal)
    print("  metal cell %6.0f um in y -> %3d + %3d y cells -> %.3e cells"
          % (metal_um, BAND_NY, ny_metal, cells))

print()
print("C: fine only UNDER THE FIN FOOTPRINT, in x and z too")
FIN = (57.71e-3, 50.01e-3)
nxf = round(FIN[0] / fine)
nzf = round(FIN[1] / coarse)
print("  fin field %.2f x %.2f mm -> %d x %d in plane = %.3e in-plane cells"
      % (FIN[0] * 1e3, FIN[1] * 1e3, nxf, nzf, nxf * nzf))
print("  x %d band y cells = %.3e cells in the band" % (BAND_NY, nxf * nzf * BAND_NY))
for metal_um in (200.0, 400.0):
    nym = max(1, round((hi[1] - lo[1] - band_h) / (metal_um * 1e-6)))
    rest_x = max(1, round((hi[0] - lo[0]) / (metal_um * 1e-6)))
    rest_z = max(1, round((hi[2] - lo[2]) / (metal_um * 1e-6)))
    print("  + surrounding metal at %4.0f um isotropic: %d x %d x %d = %.3e"
          % (metal_um, rest_x, nym, rest_z, rest_x * nym * rest_z))

print()
print("what gmshToFoam would need, at the measured 970 bytes per cell:")
for n in (50e6, 100e6, 150e6, 300e6, 1e9):
    print(f"  {n / 1e6:7.0f}M cells -> {n * 970 / 1e9:7.1f} GB")
