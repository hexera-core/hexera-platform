# Responsibility: Pin PLAN-fea-3's reading of a wall where a face's own tessellation folds over itself (cad/fea_features.SELF_BAND): a ray that leaves through the face it started from, closer than that face's tessellation error, is read through - never a micron-thin wall - while a real wall read across one face, and every face of a well-tessellated part, read as before.
# Boundaries: hand-built triangle surfaces (cad/fea_features.Surface) and cad/fea_features.wall_thickness only - no CAD kernel, no plan.
from __future__ import annotations

import numpy as np

from meshpipeline.cad import fea_features as ff

# THE DEFECT (abc_00018066_015, 6 Dec): a clean 77 mm drill-like part whose two ruled C0 B-spline flutes OpenCASCADE
# tessellated 1.8 mm off their CAD (1.6% of their triangles flipped). Rays from the flutes met their own folded
# triangles 0.0008 mm away: a "thin spot" asking for 0.0004 mm elements, 622M elements planned, 2 h in the surface mesh.

L, T = 20.0, 1.2          # the slab: 20 x 20 mm, 1.2 mm thick


def _grid(x0, x1, y0, y1, z, n, up: bool):
    xs, ys = np.linspace(x0, x1, n + 1), np.linspace(y0, y1, n + 1)
    pts = np.array([(x, y, z) for y in ys for x in xs])
    tris = []
    for j in range(n):
        for i in range(n):
            a, b = j * (n + 1) + i, j * (n + 1) + i + 1
            c, d = a + n + 1, b + n + 1
            tris += [(a, b, d), (a, d, c)] if up else [(a, d, b), (a, c, d)]
    return pts, np.array(tris)


def _side(p0, p1, p2, p3):
    return np.array([p0, p1, p2, p3], dtype=float), np.array([(0, 1, 2), (0, 2, 3)])


def _slab(*, fold: bool, defl: float | None, one_face: bool = False) -> ff.Surface:
    """A slab; `fold`: a patch of the bottom face's OWN triangles folded back 0.002 mm inside it (same label);
    `one_face`: the bottom and the top are one CAD face (a real wall read across a single face)."""
    parts = [(_grid(0, L, 0, L, 0.0, 20, up=False), 0),
             (_grid(0, L, 0, L, T, 20, up=True), 0 if one_face else 1)]
    c = [(0, 0), (L, 0), (L, L), (0, L)]
    for k in range(4):
        (xa, ya), (xb, yb) = c[k], c[(k + 1) % 4]
        parts.append((_side((xa, ya, 0), (xb, yb, 0), (xb, yb, T), (xa, ya, T)), 2 + k))
    if fold:
        parts.append((_grid(6, 14, 6, 14, 0.002, 8, up=True), 0))
    xyz, tris, label, base = [], [], [], 0
    for (p, t), lab in parts:
        xyz.append(p)
        tris.append(t + base)
        label.append(np.full(len(t), lab))
        base += len(p)
    n = 6
    return ff.Surface(xyz=np.vstack(xyz), tris=np.vstack(tris), label=np.concatenate(label),
                      names=[f"Face_{k}" for k in range(1, n + 1)], body=np.zeros(n, dtype=np.int64),
                      tol_mm=np.full(n, 1e-7), defl_mm=None if defl is None else np.full(n, defl))


def _readings(s: ff.Surface, label: int = 0) -> list[float]:
    got = ff.wall_thickness(s)
    wall = got["per_label"].get(label)
    spots = [sp["thickness"] for sp in (got.get("thin") or {}).get(label, {}).get("spots", [])]
    return [*([wall[0]] if wall else []), *spots]


def test_a_fold_with_no_tessellation_error_known_still_reads_as_before():
    """A triangle file (no deflection measured): the floor alone decides, as it always has."""
    assert min(_readings(_slab(fold=True, defl=None))) < 0.01


def test_a_fold_under_the_faces_own_tessellation_error_is_read_through():
    s = _slab(fold=True, defl=0.05)
    assert min(_readings(s)) > 1.0
    assert ff.wall_thickness(s)["min"][0] > 1.0


def test_a_fold_past_the_faces_own_tessellation_error_still_reads():
    """The band is the face's own error and no more: a well-tessellated face keeps a reading past it."""
    assert min(_readings(_slab(fold=True, defl=0.0005))) < 0.01


def test_a_real_wall_read_across_one_face_is_kept():
    s = _slab(fold=False, defl=0.05, one_face=True)
    assert abs(min(_readings(s)) - T) < 1e-6


def test_a_part_with_no_fold_reads_exactly_as_before():
    a, b = ff.wall_thickness(_slab(fold=False, defl=None)), ff.wall_thickness(_slab(fold=False, defl=0.01))
    assert {k: v[0] for k, v in a["per_label"].items()} == {k: v[0] for k, v in b["per_label"].items()}
