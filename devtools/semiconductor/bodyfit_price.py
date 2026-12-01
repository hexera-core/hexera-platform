#!/usr/bin/env python3
"""Price the real plate on the proven chain, exactly.

The chain, every stage of which has now been run on this image:

  blockMesh (coarse, ANISOTROPIC background)
  -> topoSet  (a box around the fin field)
  -> refineMesh -directions (tan1)  x N   (ONE axis at a time: measured aspect 1 -> 2 -> 4 -> 8)
  -> snappyHexMesh                        (the snap: walls on the CAD to 0.0002 um area-weighted)
  -> topoSet + splitMeshRegions -cellZonesOnly   (two conformal regions, proven identical hashes)

Why the background has to be anisotropic AND coarse. snappy's own refinement is ISOTROPIC: a level
halves all three axes, so refining a coarse background toward the channels destroys the anisotropy
that makes this affordable. And a background already fine in x everywhere is 9.0e9 cells on this
plate, because the plate is 177.5 mm wide and the cell is 7.74 um. So the anisotropy comes from
blockMesh and the LOCALITY comes from refineMesh, one axis at a time.

CORRECTED 30 Nov. This tool used to carry its OWN copy of the arithmetic, and that copy is where
`67,665,412` cells, `83,480,420` with the manifold, `108.9 GB`, `134.4 GB` and `3.94x` were all
published from. Every one of those is retracted. It was wrong twice over: it rounded the fine box's
row count where the mesh takes whichever rows the band needs, and it took the depth division count
as `round(extent / background)` where `blockMesh` writes one block per measured plane and each band
takes a WHOLE number of rows, which is 100 rows and not 98. The plate is 67,845,128 cells.

So the arithmetic is gone from here. The numbers below come from `engines/bodyfit/plan.py`, which
is the thing the chain actually prices itself with, and a second copy of a cell count is how this
file came to publish a figure no mesh on this route has. See `docs/semiconductor/COMMENSURABILITY.md`,
"The plate is 67.9M cells".
"""
import sys

sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")

from meshpipeline.engines.bodyfit.plan import (  # noqa: E402
    PEAK_BYTES_PER_CELL,
    Box,
    plan_for_passages,
)

PLATE = (177.500e-3, 41.836e-3, 101.000e-3)      # measured, clean_block.stl
BAND = (21.610178e-3, 23.110178e-3)              # measured, STEP sections, bisected to 63 nm
FIN = (57.71e-3, 50.01e-3)                       # measured, centroid histogram of the band
CHANNEL = 100.63e-6                              # measured channel width, and the cell along it
BROAD_MM = 2.112e-3                              # the serpentine and manifold passages
DELIVERED = 328_714_251

#: The plate in the CAD's own coordinates, the fin footprint, and the three measured planes the
#: background has to land on: the chip interface, the coolant floor, its ceiling. The planes are
#: what makes this a block STACK rather than a uniform background, and they are a field of the
#: plan, so the price and the dict cannot disagree.
PLATE_BOX = Box("plate", (0.0, 0.0201102, 0.0), (0.1775, 0.0619462, 0.101))
FINE_BOX = Box("fine", (0.0361, BAND[0], 0.0286), (0.0938, BAND[1], 0.0786))
PLANES = (0.020130178, BAND[0], BAND[1])

band_h = BAND[1] - BAND[0]
plan = plan_for_passages(PLATE_BOX, FINE_BOX, CHANNEL, band_h, depth_planes=PLANES)
FINE_X, fine_y, FINE_Z = plan.target_m

print("MEASURED INPUTS")
print("  plate        {:.3f} x {:.3f} x {:.3f} mm".format(*tuple(v * 1e3 for v in PLATE)))
print(f"  fin band     y {BAND[0] * 1e3:.6f} .. {BAND[1] * 1e3:.6f} mm, {band_h * 1e3:.4f} mm deep")
print(f"  fin field    {FIN[0] * 1e3:.2f} x {FIN[1] * 1e3:.2f} mm")
print(f"  target cell  {FINE_X * 1e6:.4f} x {fine_y * 1e6:.4f} x {FINE_Z * 1e6:.4f} um")
print()

# The background must reach the target cell by a whole number of halvings on each axis, or the
# fine cell is not the cell that was asked for.
LX, LY, LZ = (a.halvings for a in plan.axes)
bg = plan.background_m
print("BACKGROUND, chosen so the target cell is a whole number of halvings away")
print("  %.2f x %.2f x %.2f um   (x %d halvings, y %d, z %d)"
      % (bg[0] * 1e6, bg[1] * 1e6, bg[2] * 1e6, LX, LY, LZ))
# The DEPTH count is the bands' rows summed, not round(extent / background): blockMesh writes one
# block per measured plane and no band may take a fraction of a row.
div = plan.stack_divisions()
n_bg = div[0] * div[1] * div[2]
print("  divisions %d x %d x %d = %s background cells" % (div + (f"{n_bg:,}",)))
ud = plan.divisions()
print(f"  a uniform background would take {ud[0]} x {ud[1]} x {ud[2]}, which is the arithmetic")
print("  this file used to print, and no mesh on this route has it")
print("  blockMesh RAM, at the measured 1.61 kB per cell: %.2f GB"
      % (n_bg * PEAK_BYTES_PER_CELL / 1e9))
for b in plan.bands():
    print(f"    {b['rows']:2d} row(s) of {b['extent_m'] / b['rows'] * 1e6:8.3f} um   "
          f"{'fine box' if b['in_fine'] else ''}")
print()

print("THE FIN BOX, refined one axis at a time")
box_div = (plan.fine_box_divisions()[0],
           sum(b["rows"] for b in plan.bands() if b["in_fine"]),
           plan.fine_box_divisions()[2])
n_box_bg = box_div[0] * box_div[1] * box_div[2]
gain = 2 ** (LX + LY + LZ)
n_box = n_box_bg * gain
print("  box %d x %d x %d = %s cells at the background" % (box_div + (f"{n_box_bg:,}",)))
guess = plan.fine_box_divisions()[1]
short_um = (band_h - guess * plan.delivered_background_m[1]) * 1e6
print(f"  its {box_div[1]} depth rows are COUNTED off the band it spans, not")
print(f"  round(extent / background), which gives {guess} and under-covers the "
      f"{band_h * 1e3:.3f} mm band")
print(f"  by {short_um:.1f} um of coolant")
print("  x%d after %d halvings (x%d in x, x%d in y, x%d in z) = %s cells"
      % (gain, LX + LY + LZ, 2 ** LX, 2 ** LY, 2 ** LZ, f"{n_box:,}"))
total = plan.stack_cells()
assert total == n_bg - n_box_bg + n_box, (total, n_bg - n_box_bg + n_box)
print()
print("  PLATE + FIN BAND  {} cells".format(f"{total:,}"))
print()

print("THE BROAD PASSAGES, which the background alone does not resolve")
print(f"  broad passage {BROAD_MM * 1e3:.3f} mm; the background gives {BROAD_MM / bg[0]:.2f} across in x and {BROAD_MM / bg[2]:.2f} in z")
need = 12
for lv in (1, 2, 3):
    across_x = BROAD_MM / (bg[0] / 2 ** lv)
    across_z = BROAD_MM / (bg[2] / 2 ** lv)
    print("    %d isotropic level(s): %.1f across in x, %.1f across in z%s"
          % (lv, across_x, across_z, "   <- meets 12" if min(across_x, across_z) >= need else ""))
print("  snappy's refinementSurfaces does this isotropically, which is right here: the broad")
print("  passage is 2.1 mm and does not need anisotropy. Allow it on the manifold surface only.")
print()

# The manifold band, as an upper bound: isotropic refinement over its whole y slab would be the
# worst case, and refining only the surface is far less. State both.
MANIFOLD_Y = (24.110e-3, 33.446e-3)
man_h = MANIFOLD_Y[1] - MANIFOLD_Y[0]
man_bg = round(PLATE[0] / bg[0]) * max(1, round(man_h / bg[1])) * round(PLATE[2] / bg[2])
print("MANIFOLD ALLOWANCE")
print("  its y slab is {:.3f} mm = {} background cells".format(man_h * 1e3, f"{man_bg:,}"))
print("  2 isotropic levels over the WHOLE slab (worst case): {} cells".format(f"{man_bg * 64:,}"))
print("  2 levels on the SURFACE only, at the measured 3.02 faces per cell on a hex mesh, is a")
print("  shell and not a volume, so the real figure sits far below that worst case.")
print()

print("TOTALS")
lo = total
hi = total + man_bg * 8        # a shell-ish allowance, 2 levels over an eighth of the slab
print("  fin band + plate metal                 {}".format(f"{lo:,}"))
print("  plus a manifold allowance              {}".format(f"{hi:,}"))
print("  against the DELIVERED mesh             {}   at a median 3.9988 across".format(f"{DELIVERED:,}"))
print(f"  so {DELIVERED / hi:.2f}x FEWER cells at {100.63e-6 / FINE_X / 3.9988:.2f}x the resolution")
print()
print("MEMORY, and this is the ceiling")
for n, label in ((lo, "fin band + metal"), (hi, "with manifold")):
    print("  %-22s %s cells -> snappy %.1f GB at 1.61 kB/cell, %.1f GB at the 1.25x margin"
          % (label, f"{n:,}", n * PEAK_BYTES_PER_CELL / 1e9,
             n * PEAK_BYTES_PER_CELL * 1.25 / 1e9))
print("  (the 1.25x margin is the one `plan.refuse_for_memory` applies, so it is the figure a box")
print("   has to be provisioned against)")
print("  (gmshToFoam's 970 B/cell does not apply: snappy writes polyMesh directly)")
print()
print("WHAT THIS LAPTOP CAN DO, at 13 GB available")
print("  %.1fM cells" % (13e9 / 1610 / 1e6))
print("  so the full run needs a VM, and the window probes stay here.")
