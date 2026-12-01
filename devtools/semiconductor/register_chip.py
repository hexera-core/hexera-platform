#!/usr/bin/env python3
"""Register the chip against the plate so their mating faces are ONE plane.

WHY THIS EXISTS. `chip_fit.stl` and `clean_block.stl` overlap by 19.999221 um, and that was
written up as a fault in the customer's CAD. It is not. Measured here:

  the chip STL spans the ECXML's SOLID stack exactly - `chip_solder.3.1`'s bottom at z 3.600 mm to
  `TIM_ASIC.1`'s top at z 7.149 mm, extent 3.549000 mm against the STL's 3.549000 mm, agreeing to
  0.040 nm at both ends under one translation. So the STL is right and self-consistent.

  the ECXML's own model top is z 7.171 mm, 22 um ABOVE the TIM, and that 22 um is the 2D
  heat-source footprints (`AID.1`, `XCD0.1`..) carrying Icepak's 1 mm SENTINEL in their size along
  their normal. They are not material. (The same sentinel the 2D-plate gap rule exists for.)

  the customer's ECXML says NOTHING about where the chip sits relative to the plate. That
  registration is ours, and ours put the TIM top 19.999221 um INSIDE the plate.

So the fix is a translation of 19.999221 um, not a question for Corintis. With it the TIM top and
the plate's bottom face are the same plane, which is what a conformal interface needs, and the
19.978 um band that forced a single blockMesh row at aspect ratio 25 stops existing.

Usage: register_chip.py [--write]   (prints the measurement; --write emits the registered STL)
"""
from __future__ import annotations

import struct
import sys

import numpy as np

CHIP = "/home/rehaan/clean_stl/chip_fit.stl"
PLATE = "/home/rehaan/clean_stl/clean_block.stl"
OUT = "/home/rehaan/clean_stl/chip_registered.stl"
#: The ECXML's own solid stack, in its own frame: `chip_solder.3.1`.lo to `TIM_ASIC.1`.hi.
ECXML_SOLID = (3.600e-3, 7.149e-3)
#: Everything above the TIM in that file is a 2D heat-source footprint carrying a 1 mm sentinel.
ECXML_MODEL_TOP = 7.171e-3


def read_binary_stl(path):
    with open(path, "rb") as f:
        header = f.read(80)
        n = int(np.frombuffer(f.read(4), dtype="<u4")[0])
        raw = np.frombuffer(f.read(50 * n), dtype=np.uint8).reshape(n, 50).copy()
    normals = raw[:, :12].view("<f4").reshape(n, 3).astype(float)
    tri = raw[:, 12:48].view("<f4").reshape(n, 3, 3).astype(float)
    attr = raw[:, 48:50].copy()
    return header, normals, tri, attr


def write_binary_stl(path, header, normals, tri, attr):
    n = len(tri)
    with open(path, "wb") as f:
        f.write(header[:80].ljust(80, b"\0"))
        f.write(struct.pack("<I", n))
        for i in range(n):
            f.write(np.asarray(normals[i], dtype="<f4").tobytes())
            f.write(np.asarray(tri[i], dtype="<f4").tobytes())
            f.write(bytes(attr[i]))


def span(tri, axis):
    p = tri.reshape(-1, 3)
    return p[:, axis].min(), p[:, axis].max()


header, normals, tri, attr = read_binary_stl(CHIP)
_h2, _n2, ptri, _a2 = read_binary_stl(PLATE)

c_lo, c_hi = span(tri, 1)
p_lo, _p_hi = span(ptri, 1)
shift = p_lo - c_hi                      # negative: the chip comes DOWN

e_lo, e_hi = ECXML_SOLID
print("THE MEASUREMENT")
print(f"  chip_fit.stl        y {c_lo * 1e3:.9f} .. {c_hi * 1e3:.9f} mm   "
      f"extent {(c_hi - c_lo) * 1e3:.9f} mm")
print(f"  the ECXML solid     z {e_lo * 1e3:.9f} .. {e_hi * 1e3:.9f} mm   "
      f"extent {(e_hi - e_lo) * 1e3:.9f} mm")
print(f"  agree to            {abs((c_hi - c_lo) - (e_hi - e_lo)) * 1e9:.4f} nm, so the STL is "
      f"the solid stack and nothing else")
print(f"  the ECXML model top z {ECXML_MODEL_TOP * 1e3:.9f} mm, which is "
      f"{(ECXML_MODEL_TOP - e_hi) * 1e6:.3f} um of 2D heat-source SENTINEL above the TIM")
print()
print(f"  plate bottom face   y {p_lo * 1e3:.9f} mm")
print(f"  chip top (TIM top)  y {c_hi * 1e3:.9f} mm")
print(f"  OUR placement put it {-shift * 1e6:.6f} um inside the plate")
print()
print(f"THE FIX: translate the chip by {shift * 1e6:.9f} um in y. "
      f"Not a question for the customer.")

if "--write" in sys.argv:
    tri[:, :, 1] += shift
    write_binary_stl(OUT, header, normals, tri, attr)
    _h, _n, back, _a = read_binary_stl(OUT)
    b_lo, b_hi = span(back, 1)
    print()
    print(f"WROTE {OUT} and read it back:")
    print(f"  y {b_lo * 1e3:.9f} .. {b_hi * 1e3:.9f} mm   "
          f"extent {(b_hi - b_lo) * 1e3:.9f} mm")
    verdict = "ONE PLANE" if abs(b_hi - p_lo) < 1e-9 else "STILL OFF"
    print(f"  TIM top minus plate bottom = {(b_hi - p_lo) * 1e6:.6f} um   {verdict}")
    print(f"  triangles {len(back)} (was {len(tri)}), "
          f"extent change {abs((b_hi - b_lo) - (c_hi - c_lo)) * 1e9:.4f} nm")
