# Responsibility: Hexahedra made by splitting tetrahedra that are never inverted: gmsh splits them as it always did
#                 (its new nodes on the curved CAD), and the new nodes of any hexahedron that comes out folded or
#                 under the product's shape floor move toward their straight places, worked out from the split itself,
#                 only as far as needed.
# Boundaries: runs inside the gmsh FEA route's child on the live gmsh model, after the tetrahedra are made; it moves
#             nodes and never adds or removes an element.
# Collaborates with: engineer/routes/gmsh_fea.py (_generate calls split).
"""WHY gmsh's own split inverts hexahedra (19 Dec, the 2 mm bracket: 4 inverted, worst scaled Jacobian -44).

Splitting a straight tetrahedron into four hexahedra (its corners, edge middles, face centres and centre) is an affine
image of the split of a regular one, so it is always valid. gmsh places the new nodes on the curved tetrahedron
instead - on a curved face, at the middle of their parents IN THE FACE'S PARAMETERS - which follows the CAD and gives
better shapes everywhere but one place: across the seam of a periodic face (a hole's cylinder) that middle is on the
far side of the hole, and the hexahedra round it fold. It also numbers a few hexahedra inside out (the flange: every
corner turned the wrong way on a well-shaped element); those are renumbered first.

So gmsh's split stands, and only where a hexahedron comes out under the floor do its new nodes move toward straight, a
quarter of the way at a time. The straight place of each new node is read from the split's own hexahedra (their edges
join corner - edge middle - face centre - centre): an edge middle between the two corners it joins, a face centre at
the mean of the edge middles it joins, a centre at the mean of the face centres; a corner refine() moved goes back to
where it was on the tetrahedra. Rounds go on while a hexahedron is
under the floor: no node moves past straight, and a hexahedron with every node straight is valid, so they end with
every element valid. The mesh is a little less true to the curve just there, and the build says by how much. A local
fix, never fatal."""
from __future__ import annotations

from typing import Any

import numpy as np

#: gmsh's linear hexahedron
HEX8 = 5
#: steps from gmsh's place to straight: a node of a hexahedron under the floor moves one step a round, so it goes only
#: as far as its hexahedra need
STEPS = 4
#: each corner of gmsh's hexahedron and its three neighbours, in the order that gives a positive Jacobian
HEX_CORNER = ((0, 1, 3, 4), (1, 2, 0, 5), (2, 3, 1, 6), (3, 0, 2, 7), (4, 7, 5, 0), (5, 4, 6, 1), (6, 5, 7, 2),
              (7, 6, 4, 3))
#: the twelve edges of gmsh's hexahedron (its node order)
HEX_EDGES = ((0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7))


def _hex_quality(gmsh) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(element tags, their 8 nodes, minimum scaled Jacobian) of every linear hexahedron."""
    tags, nodes = gmsh.model.mesh.getElementsByType(HEX8)
    if not len(tags):
        return np.zeros(0, dtype=np.int64), np.zeros((0, 8), dtype=np.int64), np.zeros(0)
    q = np.asarray(gmsh.model.mesh.getElementQualities(list(tags), "minSJ"))
    return np.asarray(tags, dtype=np.int64), np.asarray(nodes, dtype=np.int64).reshape(-1, 8), q


def corner_jacobians(xyz: np.ndarray) -> np.ndarray:
    """The scaled Jacobian at each of the 8 corners of each hexahedron (n, 8, 3) -> (n, 8)."""
    out = np.empty(xyz.shape[:2])
    for k, (c, a, b, d) in enumerate(HEX_CORNER):
        e1, e2, e3 = xyz[:, a] - xyz[:, c], xyz[:, b] - xyz[:, c], xyz[:, d] - xyz[:, c]
        n = np.linalg.norm(e1, axis=1) * np.linalg.norm(e2, axis=1) * np.linalg.norm(e3, axis=1)
        out[:, k] = np.einsum("ij,ij->i", e1, np.cross(e2, e3)) / np.where(n > 0, n, 1.0)
    return out


def _turn_inside_out(gmsh, tags: np.ndarray, conn: np.ndarray, flat: dict[int, np.ndarray],
                     pos: dict[int, np.ndarray]) -> int:
    """Renumber the hexahedra gmsh's split numbered inside out (19 Dec, the flange: the exact split of a valid
    tetrahedron read as inverted, -3.14, because every corner turns the wrong way). Read on the straight places,
    where a hexahedron of a valid tetrahedron has all eight corners one way: all turned over is the numbering, never
    the shape. Returns how many were renumbered."""
    X = np.array([[flat.get(int(n), pos[int(n)]) for n in row] for row in conn])
    flip = np.nonzero((corner_jacobians(X) < 0).all(axis=1))[0] if len(X) else np.zeros(0, dtype=np.int64)
    if len(flip):
        gmsh.model.mesh.reverseElements(tags[flip].tolist())
    return int(len(flip))


def _corners(tags: np.ndarray, xyz: np.ndarray, before: np.ndarray) -> dict[int, np.ndarray]:
    """The split's corner nodes, each with where it was on the tetrahedra. refine() numbers the nodes afresh and may
    move a corner on a curved face by a hair (0.12 mm on the flange, enough to fold a thin tetrahedron's hexahedra),
    so a corner is found by where it is: the nearest node, taken when it is under a quarter of the way to that
    corner's nearest other corner (a new node of the split sits at least half an edge from every corner)."""
    from scipy.spatial import cKDTree
    if len(before) < 2 or not len(xyz):
        return {}
    near, _i = cKDTree(before).query(before, k=2)
    d, i = cKDTree(xyz).query(before, k=1)
    ok = d < 0.25 * near[:, 1]
    return {int(tags[j]): before[k] for k, j in zip(np.nonzero(ok)[0], i[ok])}


def straight_places(conn: np.ndarray, old: dict[int, np.ndarray]) -> dict[int, np.ndarray]:
    """Where each node of the split would sit on the straight tetrahedra, from the hexahedra's edges: a corner where
    it was on the tetrahedra (`old`); an edge middle (a new node joined to a corner) between the corners it joins; a
    face centre (joined to edge middles but no corner) at the mean of those; a centre (the rest) at the mean of the
    face centres it joins."""
    pairs = np.concatenate([conn[:, [a, b]] for a, b in HEX_EDGES])
    pairs = np.unique(np.sort(pairs, axis=1), axis=0)
    nbrs: dict[int, set[int]] = {}
    for a, b in pairs.tolist():
        nbrs.setdefault(a, set()).add(b)
        nbrs.setdefault(b, set()).add(a)
    out: dict[int, np.ndarray] = {n: old[n] for n in nbrs if n in old}
    edge = {n for n in nbrs if n not in old and any(m in old for m in nbrs[n])}
    for n in edge:
        out[n] = np.mean([old[m] for m in nbrs[n] if m in old], axis=0)
    faces = {n for n in nbrs if n not in old and n not in out and any(m in edge for m in nbrs[n])}
    for n in faces:
        out[n] = np.mean([out[m] for m in nbrs[n] if m in edge], axis=0)
    for n in nbrs:
        if n not in old and n not in out:
            got = [out[m] for m in nbrs[n] if m in faces]
            if got:
                out[n] = np.mean(got, axis=0)
    return out


def split(gmsh, floor: float) -> dict[str, Any]:
    """Split the tetrahedra of the live model into hexahedra (gmsh's split), every one valid and at or above `floor`
    (the product's shape floor, scaled Jacobian) where straight can reach it. Returns what was done: new nodes left
    where gmsh put them, new nodes moved toward straight and the most any moved (mm), hexahedra inverted or under the
    floor at the end, the worst shape."""
    before = np.asarray(gmsh.model.mesh.getNodes()[1], float).reshape(-1, 3)
    subdivide = gmsh.option.getNumber("Mesh.SubdivisionAlgorithm")
    gmsh.option.setNumber("Mesh.SubdivisionAlgorithm", 2)          # refine() splits each tetrahedron in four
    try:
        gmsh.model.mesh.refine()
    finally:
        gmsh.option.setNumber("Mesh.SubdivisionAlgorithm", subdivide)
    etags, conn, q = _hex_quality(gmsh)
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    tags = np.asarray(tags, dtype=np.int64)
    xyz = np.asarray(xyz, float).reshape(-1, 3)
    pos = dict(zip(tags.tolist(), xyz))
    old = _corners(tags, xyz, before)
    turned = 0
    new = len(tags) - len(old)          # the corners refine() moved count among the nodes moved, if they move
    step: dict[int, int] = {}
    off = 0.0
    if len(q) and (q < floor).any():
        # only hexahedra of the split's own pattern (one corner each) are read; a node of any other stays put
        one = np.isin(conn, np.fromiter(old, dtype=np.int64)).sum(axis=1) == 1
        flat = straight_places(conn[one], old)
        turned = _turn_inside_out(gmsh, etags[one], conn[one], flat, pos)
        if turned:
            etags, conn, q = _hex_quality(gmsh)
        flat = {n: p for n, p in flat.items() if np.any(p != pos[n])}        # a node already straight never moves
        # ends: each round moves a node one step, and no node moves past straight, where every hexahedron is valid
        while True:
            back = {int(n) for n in conn[q < floor].ravel() if int(n) in flat and step.get(int(n), 0) < STEPS}
            if not back:
                break
            for n in back:
                step[n] = step.get(n, 0) + 1
                gmsh.model.mesh.setNode(n, (pos[n] + step[n] / STEPS * (flat[n] - pos[n])).tolist(), [])
            _t, conn, q = _hex_quality(gmsh)
        off = max((step[n] / STEPS * float(np.linalg.norm(flat[n] - pos[n])) for n in step), default=0.0)
    return {"as_gmsh_placed": new - sum(n not in old for n in step), "renumbered": turned, "moved": len(step), "moved_mm": round(off, 4),
            "inverted": int((q <= 0).sum()), "under_floor": int((q < floor).sum()),
            "worst": round(float(q.min()), 4) if len(q) else None}


def words(rec: dict[str, Any]) -> str:
    """The build's note on the split, "" when every new node stayed where gmsh put it."""
    if not rec.get("moved"):
        return ""
    return (f"{rec['moved']:,} new node(s) of the split were moved toward straight, up to {rec.get('moved_mm', 0):.2g} "
            "mm, where placing them on the curved CAD folded or spoiled their hexahedra (the mesh is that much less "
            "true to those curves there)")
