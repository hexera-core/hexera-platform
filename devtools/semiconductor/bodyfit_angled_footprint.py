#!/usr/bin/env python3
"""How much of the fin field's FOOTPRINT holds angled wall, and what a local z refinement costs.

The aspect sweep found the cliff: at an along-channel cell of 100.63 um an angled window reports
317 highly skew faces and 2 illegal ones, and at 30.96 um it reports 10 and ZERO. So the fix is a
finer cell ALONG the channel - but only 9.83% of the band's wall AREA is angled, and paying for a
3.25x finer z over the whole fin field would be 191M cells where 58.9M buys the same 13.00 across.

refineMesh takes one axis inside a named cellSet, so the finer z can be local. This measures how
much footprint those cellSets would have to cover.
"""
import numpy as np

STL = "/home/rehaan/corintis_fitted/fluid.stl"
BAND = (0.0216102, 0.0231100)
FIN_FOOTPRINT_MM2 = 57.71 * 50.01
#: The along-channel cell the sweep showed clean, and the one it showed dirty.
Z_CLEAN_UM, Z_DIRTY_UM = 30.96, 100.63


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
head = np.degrees(np.arctan2(np.abs(uv[:, 2]), np.abs(uv[:, 0])))
fold = np.minimum(head, 90.0 - head)
ang = fold >= 0.5

print(f"band vertical wall: {av.sum():.6e} m2, of which {100 * av[ang].sum() / av.sum():.4f}% is angled")
print()

# How much FOOTPRINT a cellSet around the angled wall has to cover, at several box sizes. A bigger
# box is easier to write and covers more; a smaller one is tighter and needs more boxes.
for mm in (0.5, 1.0, 2.0, 4.0):
    B = mm * 1e-3
    xi_a = np.floor(cv[ang, 0] / B).astype(int)
    zi_a = np.floor(cv[ang, 2] / B).astype(int)
    cells_angled = set(zip(xi_a.tolist(), zi_a.tolist()))
    xi_all = np.floor(cv[:, 0] / B).astype(int)
    zi_all = np.floor(cv[:, 2] / B).astype(int)
    cells_all = set(zip(xi_all.tolist(), zi_all.tolist()))
    share = len(cells_angled) / len(cells_all)
    foot = len(cells_angled) * mm * mm
    print("%4.1f mm boxes: %5d of %5d hold angled wall (%5.1f%%), %8.2f mm2 of the "
          "%.0f mm2 field (%.1f%%)"
          % (mm, len(cells_angled), len(cells_all), 100 * share, foot, FIN_FOOTPRINT_MM2,
             100 * foot / FIN_FOOTPRINT_MM2))

print()
print("what a LOCAL z refinement costs, against a global one")
#: From the engine's own plan: the fin box is 58,916,864 cells at 13.00 across.
FIN_CELLS = 58_916_864
BG_CELLS = 8_806_084 - 57_536
factor = Z_DIRTY_UM / Z_CLEAN_UM
print(f"  the along-channel cell goes {Z_DIRTY_UM:.2f} -> {Z_CLEAN_UM:.2f} um, a factor of {factor:.2f}")
levels = int(np.ceil(np.log2(factor)))
print("  which is %d halving(s) in z, so a factor of %d" % (levels, 2 ** levels))
print("  GLOBAL : {} cells in the fin box -> {} total".format(f"{FIN_CELLS * 2 ** levels:,}", f"{FIN_CELLS * 2 ** levels + BG_CELLS:,}"))
for mm in (1.0, 2.0):
    B = mm * 1e-3
    xi_a = np.floor(cv[ang, 0] / B).astype(int)
    zi_a = np.floor(cv[ang, 2] / B).astype(int)
    xi_all = np.floor(cv[:, 0] / B).astype(int)
    zi_all = np.floor(cv[:, 2] / B).astype(int)
    share = len(set(zip(xi_a.tolist(), zi_a.tolist()))) / \
        len(set(zip(xi_all.tolist(), zi_all.tolist())))
    local = FIN_CELLS * (1 - share) + FIN_CELLS * share * 2 ** levels
    print("  LOCAL {:.0f} mm boxes over {:.1f}% of the field -> {} cells in the fin box -> "
          "{} total ({:.2f}x the unrefined plan)".format(mm, 100 * share, f"{int(local):,}", f"{int(local + BG_CELLS):,}",
             (local + BG_CELLS) / (FIN_CELLS + BG_CELLS)))

print()
print("against the delivered mesh, 328,714,251 cells at a median 3.9988 across")
