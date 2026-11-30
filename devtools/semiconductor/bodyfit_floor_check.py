#!/usr/bin/env python3
"""Did the mesh that reported 59 nanometres actually CONTAIN the channel floor?

The claim on record is that aligning the block to the measured band took the wall error from 50 um
to 59 nanometres. The suspicion is that it did something else: it moved the floor OUT OF THE DOMAIN.
A block whose y runs exactly from the coolant floor to its ceiling makes the floor and ceiling part
of the domain BOUNDARY, so they land on the `window` patch and never on the wall patch at all - and
a wall error measured over a patch with no floor in it is a sidewall error wearing the wall's name.

So: for every mesh built today, count how much of the wall patch is normal to the COARSE axis.
"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, "/home/rehaan/hexera-platform-semi/src")
from meshpipeline.engines.bodyfit import measure as M  # noqa: E402

FLUID = "/home/rehaan/corintis_fitted/fluid.stl"
BAND = (0.021610178, 0.023110000)

CASES = [
    ("bf/ref_aniso", "coolant", "y overhangs the band, floor INSIDE the domain"),
    ("bf/t_yfit", "coolant", "y exactly ON the band (the 59 nm claim)"),
    ("bf/eng2", "fluid_to_solid", "engine chain, y exactly on the band"),
    ("bf/z1", "coolant_to_metal", "two-zone probe, y exactly on the band"),
    ("af/tri3", "fluid_to_solid", "three regions, single y block"),
    ("af/tri4", "fluid_to_solid", "three regions, multi-block y"),
]

with open(FLUID, "rb") as f:
    f.read(80)
    n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
    raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50)
tri_all = raw[:, :48].copy().view("<f4").reshape(n, 4, 3)[:, 1:, :].astype(float)
tlo_all, thi_all = tri_all.min(axis=1), tri_all.max(axis=1)

print(f"{'case':<16} {'patch':<18} {'faces':>7} {'y-norm':>7} {'y-area%':>8} "
      f"{'awm um':>9} {'p99 um':>9} {'max um':>9}")
for rel, patch, note in CASES:
    base = Path("/home/rehaan") / rel
    pm = base / "constant" / "fluid" / "polyMesh"
    if not pm.exists():
        pm = base / "constant" / "coolant" / "polyMesh"
    if not pm.exists():
        pm = base / "constant" / "polyMesh"
    try:
        p = M.patch_geometry(pm, patch)
    except Exception as e:                                       # noqa: BLE001
        print(f"{rel:<16} {patch:<18} could not read: {str(e)[:50]}")
        continue
    m = (p.centre[:, 1] >= BAND[0]) & (p.centre[:, 1] <= BAND[1])
    c, u, a = p.centre[m], p.normal[m], p.area[m]
    if not len(c):
        print(f"{rel:<16} {patch:<18} nothing in the band")
        continue
    keep = np.ones(len(tri_all), dtype=bool)
    for i in range(3):
        keep &= (thi_all[:, i] >= c[:, i].min() - 3e-3) & (tlo_all[:, i] <= c[:, i].max() + 3e-3)
    d = M.distance_to_surface(c, tri_all[keep], chunk=200) * 1e6
    yn = np.abs(u[:, 1]) > 0.9
    print(f"{rel:<16} {patch:<18} {len(c):>7} {int(yn.sum()):>7} "
          f"{100 * a[yn].sum() / a.sum():>8.2f} "
          f"{float((d * (a / a.sum())).sum()):>9.4f} {np.percentile(d, 99):>9.4f} "
          f"{d.max():>9.4f}   {note}")

print()
print("A wall patch with ZERO y-normal faces does not contain the channel floor or ceiling, so an")
print("error measured over it is a SIDEWALL error. Any mesh a customer gets contains the floor.")
