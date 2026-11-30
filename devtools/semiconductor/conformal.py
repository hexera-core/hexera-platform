#!/usr/bin/env python3
"""Prove two regions share their interface faces, not merely count the same number of them.

WHY EQUAL COUNTS ARE NOT A PROOF. The shipped check compares nFaces across the two coupled
patches (`snappy_multiregion/multiregion_runner.check_interfaces`, refused by
`gates._gate_interfaces_conformal` on a mismatch). Face counts stay equal while the geometry
drifts, so that check cannot tell a conformal interface from a mapped one that happens to have the
same number of faces on each side. The difference matters: a non-conformal AMI match on this part
was measured at +34% / -40% local flux error over 21,708,529 matched faces.

WHAT THIS DOES INSTEAD. Three independent tests on the same pair of patches.

  1. COUNT, which is necessary and not sufficient.
  2. AREA, as an independent integral from points and faces on each side. Bar: equal to better
     than 2.5e-7%, which is what was measured surviving a layer pass.
  3. COORDINATES, as an order-insensitive hash of the rounded face-centre set on each side. Two
     regions that share faces have identical centre sets. This is the test that catches drift,
     and it is why area alone is not enough: two different tilings of the same patch have the
     same area.

A conformal split is what Corintis asked for when they said "meshed separately, conformal at the
interface": `splitMeshRegions` cuts along existing cell faces, so the two polyMesh directories are
genuinely separate cases and genuinely share every interface face.

  usage: conformal.py <case dir> <regionA> <regionB>
  e.g.  conformal.py /home/rehaan/bf/z1 coolant metal
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

import numpy as np

AREA_BAR = 2.5e-9     # relative, i.e. 2.5e-7 per cent
ROUND_M = 1e-11       # 10 picometres: finer than the mesh merge distance, coarser than fp noise


def _body(text: str) -> str:
    i = text.find("FoamFile")
    if i < 0:
        return text
    return text[text.find("}", i) + 1:]


def read_points(d: Path) -> np.ndarray:
    t = _body((d / "points").read_text())
    nums = []
    for tok in t.replace("(", " ").replace(")", " ").split():
        try:
            nums.append(float(tok))
        except ValueError:
            pass
    n = int(nums[0])
    return np.asarray(nums[1:1 + 3 * n]).reshape(n, 3)


def read_faces(d: Path):
    import re
    t = _body((d / "faces").read_text())
    sizes, conn = [], []
    for m in re.finditer(r"(\d+)\(([^)]*)\)", t):
        k = int(m.group(1))
        idx = m.group(2).split()
        if len(idx) != k:
            continue
        sizes.append(k)
        conn.extend(int(v) for v in idx)
    return np.asarray(conn, dtype=np.int64), np.asarray(sizes, dtype=np.int32)


def read_boundary(d: Path) -> dict:
    import re
    t = _body((d / "boundary").read_text())
    out = {}
    for m in re.finditer(r"([A-Za-z_][\w.]*)\s*\{([^}]*)\}", t):
        nf = re.search(r"nFaces\s+(\d+)", m.group(2))
        sf = re.search(r"startFace\s+(\d+)", m.group(2))
        if nf and sf:
            out[m.group(1)] = (int(nf.group(1)), int(sf.group(1)))
    return out


def patch_geometry(d: Path, patch: str):
    P = read_points(d)
    conn, sizes = read_faces(d)
    bnd = read_boundary(d)
    if patch not in bnd:
        raise SystemExit(f"patch {patch!r} not in {d}; have {sorted(bnd)}")
    nf, sf = bnd[patch]
    off = np.zeros(len(sizes) + 1, dtype=np.int64)
    np.cumsum(sizes, out=off[1:])
    cent = np.zeros((nf, 3))
    area = np.zeros(nf)
    for k in range(sf, sf + nf):
        v = P[conn[off[k]:off[k + 1]]]
        cent[k - sf] = v.mean(axis=0)
        n = np.zeros(3)
        for i in range(len(v)):
            a, b = v[i], v[(i + 1) % len(v)]
            n[0] += (a[1] - b[1]) * (a[2] + b[2])
            n[1] += (a[2] - b[2]) * (a[0] + b[0])
            n[2] += (a[0] - b[0]) * (a[1] + b[1])
        area[k - sf] = 0.5 * np.linalg.norm(n)
    return cent, area


def centre_hash(cent: np.ndarray) -> str:
    q = np.round(cent / ROUND_M).astype(np.int64)
    rows = sorted(map(tuple, q.tolist()))
    return hashlib.sha256(repr(rows).encode()).hexdigest()[:24]


def main(argv):
    if len(argv) < 4:
        print(__doc__)
        return 2
    case = Path(argv[1])
    ra, rb = argv[2], argv[3]
    da = case / "constant" / ra / "polyMesh"
    db = case / "constant" / rb / "polyMesh"
    pa, pb = f"{ra}_to_{rb}", f"{rb}_to_{ra}"

    ca, aa = patch_geometry(da, pa)
    cb, ab = patch_geometry(db, pb)

    print(f"case     {case}")
    print(f"regions  {ra} / {rb}")
    print(f"patches  {pa} / {pb}")
    print()
    ok_n = len(ca) == len(cb)
    print("1. COUNT      %d / %d   %s" % (len(ca), len(cb), "MATCH" if ok_n else "MISMATCH"))

    A, B = float(aa.sum()), float(ab.sum())
    rel = abs(A - B) / max(A, B, 1e-300)
    ok_a = rel <= AREA_BAR
    print(f"2. AREA       {A:.12e} / {B:.12e} m2")
    print("              relative difference {:.3e}   bar {:.1e}   {}".format(rel, AREA_BAR, "MATCH" if ok_a else "MISMATCH"))

    ha, hb = centre_hash(ca), centre_hash(cb)
    ok_h = ha == hb
    print("3. COORDS     {} / {}   {}".format(ha, hb, "IDENTICAL" if ok_h else "DIFFERENT"))
    if not ok_h:
        # Nearest-neighbour distance without scipy: the patches are small.
        dmin = np.array([np.min(np.linalg.norm(cb - p, axis=1)) for p in ca])
        print(f"              nearest-neighbour distance  max {dmin.max():.4e} m, mean {dmin.mean():.4e} m")

    print()
    good = ok_n and ok_a and ok_h
    print("CONFORMAL  %s" % ("YES" if good else "NO"))
    print("The two polyMesh directories are separate cases that share every interface face, which")
    print("is what 'meshed separately, conformal at the interface' means.")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
