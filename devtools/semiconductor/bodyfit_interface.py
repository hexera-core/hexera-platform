#!/usr/bin/env python3
"""Where is the chip-to-plate interface, exactly, and do the two surfaces share a plane?

A conformal interface needs the two materials to meet on ONE plane. The bounding boxes say the chip
tops out at y = 20.130 mm and the plate bottoms at y = 20.110 mm, so they overlap by 20 um - and
20 um of overlap means the region between them is inside BOTH closed surfaces, which is the nested
case that floods OpenFOAM with "already marked as being in zone" once per cell.

So measure it rather than assume: how much area each surface puts on each y plane near 20.1 mm, and
whether either plane is flat.
"""
import numpy as np

PLATE = "/home/rehaan/clean_stl/clean_block.stl"
CHIP = "/home/rehaan/clean_stl/chip_fit.stl"
FLUID = "/home/rehaan/corintis_fitted/fluid.stl"


def read(path):
    with open(path, "rb") as f:
        f.read(80)
        n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
        raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
    return raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)


def planes(path, label, lo, hi):
    tri = read(path)
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    area = 0.5 * np.linalg.norm(cr, axis=1)
    keep = area > 0
    tri, cr, area = tri[keep], cr[keep], area[keep]
    u = cr / np.linalg.norm(cr, axis=1)[:, None]
    # horizontal faces only: the interface is a y plane
    flat = np.abs(u[:, 1]) > 0.999
    ymin = tri[:, :, 1].min(axis=1)
    ymax = tri[:, :, 1].max(axis=1)
    level = np.where(flat, 0.5 * (ymin + ymax), np.nan)
    print(f"\n{label}: {len(tri)} triangles, {int(flat.sum())} horizontal")
    print(f"  y extent {tri[:, :, 1].min() * 1e3:.4f} .. {tri[:, :, 1].max() * 1e3:.4f} mm")
    sel = flat & (level >= lo) & (level <= hi)
    if not sel.sum():
        print(f"  nothing horizontal between {lo * 1e3:.4f} and {hi * 1e3:.4f} mm")
        return
    vals = np.round(level[sel], 9)
    for y in sorted(set(vals.tolist())):
        m = sel & (np.round(level, 9) == y)
        pos = (u[m, 1] > 0).sum()
        print(f"  y = {y * 1e3:.6f} mm : {int(m.sum()):5d} faces, {area[m].sum() * 1e6:10.4f} mm2, "
              f"{pos} facing +y, {int(m.sum()) - pos} facing -y")


planes(PLATE, "plate envelope", 0.0195, 0.0215)
planes(CHIP, "chip", 0.0195, 0.0215)
planes(FLUID, "coolant", 0.0210, 0.0220)

# Does the chip reach ABOVE the plate's bottom face, and by how much in area terms?
chip = read(CHIP)
plate = read(PLATE)
PLATE_BOTTOM = plate[:, :, 1].min()
CHIP_TOP = chip[:, :, 1].max()
print()
print(f"plate bottom face  y = {PLATE_BOTTOM * 1e3:.6f} mm")
print(f"chip top face      y = {CHIP_TOP * 1e3:.6f} mm")
print(f"overlap            {(CHIP_TOP - PLATE_BOTTOM) * 1e6:.3f} um"
      if CHIP_TOP > PLATE_BOTTOM else
      f"gap                {(PLATE_BOTTOM - CHIP_TOP) * 1e6:.3f} um")
above = chip[(chip[:, :, 1].min(axis=1) >= PLATE_BOTTOM - 1e-12)]
print(f"chip triangles entirely at or above the plate bottom: {len(above)} of {len(chip)}")

# The chip's own footprint, from its horizontal faces at the top
cr = np.cross(chip[:, 1] - chip[:, 0], chip[:, 2] - chip[:, 0])
u = cr / np.linalg.norm(cr, axis=1)[:, None]
top = (np.abs(u[:, 1]) > 0.999) & (chip[:, :, 1].min(axis=1) > CHIP_TOP - 1e-9)
if top.sum():
    pts = chip[top].reshape(-1, 3)
    print(f"chip top face footprint: x {pts[:, 0].min() * 1e3:.4f}..{pts[:, 0].max() * 1e3:.4f}  "
          f"z {pts[:, 2].min() * 1e3:.4f}..{pts[:, 2].max() * 1e3:.4f} mm  "
          f"= {(pts[:, 0].max() - pts[:, 0].min()) * 1e3:.3f} x "
          f"{(pts[:, 2].max() - pts[:, 2].min()) * 1e3:.3f} mm")
