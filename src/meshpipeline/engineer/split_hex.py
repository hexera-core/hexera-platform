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
every element valid. Then each moved node on a curve or face goes back onto the CAD (its nearest point) as far as its
hexahedra allow - the largest of a full, three-quarter, half or quarter step that keeps them valid and at the floor
- so the mesh leaves the curve only where it must, and the build says by how much. Inside-out hexahedra are
renumbered by our own code (any gmsh). A local fix, never fatal."""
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
#: gmsh's hexahedra: linear, 20-node, 27-node
HEX_TYPES = (5, 17, 12)
#: a hexahedron's corners numbered the other way round (the same shape, every corner turned over)
HEX_MIRROR = (0, 3, 2, 1, 4, 7, 6, 5)
#: the corners each edge node (8-19) and face node (20-25) of gmsh's 20/27-node hexahedron sits between; 26 is the centre
HEX_EDGE_NODES = ((0, 1), (0, 3), (0, 4), (1, 2), (1, 5), (2, 3), (2, 6), (3, 7), (4, 5), (4, 7), (5, 6), (6, 7))
HEX_FACE_NODES = ((0, 1, 2, 3), (0, 1, 5, 4), (0, 3, 7, 4), (1, 2, 6, 5), (2, 3, 7, 6), (4, 5, 6, 7))
#: fractions of the way back onto the CAD tried for a moved boundary node, largest first: the largest its hexahedra take
ONTO_CAD = (1.0, 0.75, 0.5, 0.25)
#: sweeps of putting moved boundary nodes back onto the CAD: a node held off by a neighbour can go once the neighbour
#: has moved; they stop early when a sweep moves nothing
SWEEPS = 3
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


def mirror_order(nodes: int) -> list[int]:
    """The node order that numbers a gmsh hexahedron of `nodes` nodes (8, 20 or 27) the other way round."""
    out = list(HEX_MIRROR)
    if nodes >= 20:
        index = {frozenset(e): 8 + k for k, e in enumerate(HEX_EDGE_NODES)}
        out += [index[frozenset((HEX_MIRROR[a], HEX_MIRROR[b]))] for a, b in HEX_EDGE_NODES]
    if nodes == 27:
        index = {frozenset(f): 20 + k for k, f in enumerate(HEX_FACE_NODES)}
        out += [index[frozenset(HEX_MIRROR[i] for i in f)] for f in HEX_FACE_NODES] + [26]
    return out


def renumber(gmsh, flip: set[int]) -> int:
    """Number the hexahedra `flip` (element tags) the other way round, any gmsh: each volume holding one is cleared and
    its nodes and elements put back, those hexahedra in mirror order. Returns how many were renumbered."""
    done = 0
    for _d, ent in gmsh.model.getEntities(3):
        types, etags, enodes = gmsh.model.mesh.getElements(3, ent)
        hit = [np.isin(np.asarray(et, dtype=np.int64), np.fromiter(flip, dtype=np.int64)) for et in etags]
        if not any(h.any() for h in hit):
            continue
        out = []
        for ty, h, en in zip(types, hit, enodes):
            n = int(gmsh.model.mesh.getElementProperties(int(ty))[3])
            en = np.asarray(en, dtype=np.int64).reshape(-1, n)
            if int(ty) in HEX_TYPES and h.any():
                en[h] = en[h][:, mirror_order(n)]
                done += int(h.sum())
            out.append(en.ravel().tolist())
        ntags, ncoord, npar = gmsh.model.mesh.getNodes(3, ent, includeBoundary=False)
        gmsh.model.mesh.clear([(3, ent)])
        gmsh.model.mesh.addNodes(3, ent, list(ntags), list(ncoord), list(npar))
        gmsh.model.mesh.addElements(3, ent, list(types), [list(et) for et in etags], out)
    return done


def _turn_inside_out(gmsh, tags: np.ndarray, conn: np.ndarray, flat: dict[int, np.ndarray],
                     pos: dict[int, np.ndarray]) -> int:
    """Renumber the hexahedra gmsh's split numbered inside out (19 Dec, the flange: the exact split of a valid
    tetrahedron read as inverted, -3.14, because every corner turns the wrong way). Read on the straight places,
    where a hexahedron of a valid tetrahedron has all eight corners one way: all turned over is the numbering, never
    the shape. Returns how many were renumbered."""
    X = np.array([[flat.get(int(n), pos[int(n)]) for n in row] for row in conn])
    flip = np.nonzero((corner_jacobians(X) < 0).all(axis=1))[0] if len(X) else np.zeros(0, dtype=np.int64)
    return renumber(gmsh, {int(t) for t in tags[flip]}) if len(flip) else 0


def _onto_cad(gmsh, nodes: list[int], cur: dict[int, np.ndarray], etags: np.ndarray, conn: np.ndarray,
              floor: float) -> dict[str, Any]:
    """Put the moved nodes on curves and faces back onto the CAD as far as their hexahedra allow: to the CAD point
    nearest each, the largest of ONTO_CAD's steps that keeps every hexahedron round it valid and at or above the
    floor (or no worse than it was, where it was under). Returns the most any of them is off the CAD before and after
    (mm) and how many went fully back."""
    at: dict[int, list[int]] = {}
    for k, row in enumerate(conn.tolist()):
        for n in row:
            at.setdefault(n, []).append(k)
    where: dict[int, tuple[int, int]] = {}
    for n in nodes:
        _c, _p, dim, ent = gmsh.model.mesh.getNode(n)
        if dim in (1, 2):
            where[n] = (int(dim), int(ent))

    def gap(n: int) -> tuple[float, np.ndarray, list[float]]:
        on, par = gmsh.model.getClosestPoint(*where[n], cur[n].tolist())
        on = np.asarray(on, float)
        return float(np.linalg.norm(on - cur[n])), on, list(par)

    def shape(ks: list[int]) -> float:
        """The worst shape of hexahedra `ks`: the lower of gmsh's minSJ and the scaled Jacobian at their corners
        (what the delivered mesh's measure reads), so no step puts one under the floor by either."""
        if not ks:
            return 1.0
        rows = conn[ks]
        X = np.array([[gmsh.model.mesh.getNode(int(n))[0] for n in row] for row in rows], float)
        return min(float(min(gmsh.model.mesh.getElementQualities(etags[ks].tolist(), "minSJ"))),
                   float(corner_jacobians(X).min()))

    first = {n: gap(n)[0] for n in where}
    for _s in range(SWEEPS):
        moved = 0
        for n in where:
            d, on, par = gap(n)
            if d <= 1e-9 * (1.0 + float(np.abs(on).max())):
                continue
            hexes = at.get(n, [])
            bar = min(floor, shape(hexes))
            p0 = cur[n]
            for f in ONTO_CAD:
                p = p0 + f * (on - p0)
                gmsh.model.mesh.setNode(n, p.tolist(), par if f == 1.0 else [])
                if shape(hexes) >= max(bar, 1e-9):
                    cur[n] = p
                    moved += 1
                    break
            else:
                gmsh.model.mesh.setNode(n, p0.tolist(), [])
        if not moved:
            break
    last = {n: gap(n)[0] for n in where}
    return {"off_cad_mm_before": round(max(first.values(), default=0.0), 4),
            "off_cad_mm": round(max(last.values(), default=0.0), 4),
            "back_on_cad": sum(1 for n in where if last[n] <= 1e-6 < first[n])}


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
    cad: dict[str, Any] = {}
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
        if step:
            cur = {n: pos[n] + step[n] / STEPS * (flat[n] - pos[n]) for n in step}
            etags, conn, q = _hex_quality(gmsh)
            cad = _onto_cad(gmsh, sorted(step), cur, etags, conn, floor)
            etags, conn, q = _hex_quality(gmsh)
    return {"as_gmsh_placed": new - sum(n not in old for n in step), "renumbered": turned, "moved": len(step),
            "off_cad_mm_before": cad.get("off_cad_mm_before", 0.0), "off_cad_mm": cad.get("off_cad_mm", 0.0),
            "back_on_cad": cad.get("back_on_cad", 0), "inverted": int((q <= 0).sum()),
            "under_floor": int((q < floor).sum()), "worst": round(float(q.min()), 4) if len(q) else None}


def words(rec: dict[str, Any]) -> str:
    """The build's note on the split, "" when every new node stayed where gmsh put it."""
    if not rec.get("moved"):
        return ""
    off = float(rec.get("off_cad_mm") or 0.0)
    return (f"{rec['moved']:,} node(s) of the split were moved toward straight where placing them on the curved CAD "
            "folded or spoiled their hexahedra, then put back onto the CAD as far as the hexahedra allow"
            + (f": the boundary is up to {off:.2g} mm off the CAD there" if off > 0 else ": all of them are on it"))
