# Responsibility: THE SMALL-BOX FALLBACK of the brick route: a body no sweep takes whole is built as OUR bricks in rows
# everywhere but in a small box round each face that stands in the way, and only those boxes are tetrahedra - joined
# to the bricks node for node (pyramids on the bricks' own faces), never by a tie.
# Boundaries: reads the body's B-rep (OCP), runs gmsh in this process for the boxes' tetrahedra; edits no CAD.
# Collaborates with: engines/plate_prism.py (the reading), engines/plate_sweep.py (the bricks), engines/
# plate_fallback.py (gmsh start / import, the Solid it returns), engines/model_build.py (its caller).
"""PLAN-hex16: THE ROWS STAY, THE TETRAHEDRA GET A SMALL BOX.

Before, a body with one face no sweep takes (a hole across a leg, a rib's slanted face, a fillet at a boss's foot)
was cut into columns by walls through its whole height and paved by the general mesher: free quads on every face,
and tetrahedra over the whole height of every column a feature stood in. Now, read from the shape alone:

1. Every face that is neither flat on a level nor runs along the sweep axis gets a BOX along the body's own frame,
   one element size out; boxes that touch are one box; a box side near the body's end or a level goes to it.
2. The body WITH THE BOXES CUT OUT is a stepped prism again: it is built by the route's own sweep - rows, rings,
   the size set - one sweep per piece the boxes leave.
3. What the boxes hold of the body is meshed with tetrahedra ON THE BRICKS' OWN NODES: the boxes' curves are split
   at the brick nodes that lie on them, so the triangles the mesher lays on the body's surface inside a box end on
   those nodes; those triangles and the bricks' own faces on the box's sides are one closed skin, and the mesher
   only fills it: a pyramid on every brick face, tetrahedra behind. One mesh, shared nodes.
Kept only when it is the body (every element's volume positive, the volume within MIXED_VOLUME_TOL of the CAD's,
no brick face of a joint left free). Anything else: None, and the caller's older bricks-and-tetrahedra mesh is made.
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np

from meshpipeline.engines import plate_fallback as pf
from meshpipeline.engines import plate_prism as pp
from meshpipeline.engines import plate_sweep as ps

_log = logging.getLogger(__name__)

RULE_CARVE = "PLAN-hex16"
#: a box stands this many element sizes out from the face it is for (room for a pyramid and a tetrahedron)
CARVE_MARGIN = 1.0
#: a box side nearer than this many sizes to the body's end, or to one of its levels, goes to it (no thin slab)
CARVE_SNAP = 0.75
#: ... and a side pulled in off a hole's ring stays at least this many sizes from its face
CARVE_MARGIN_MIN = 0.4
#: boxes holding more than this share of the body's volume: not this way (the body is mostly not a prism)
CARVE_MOST = 0.6

_KINDS = {4: ("CTETRA", 4), 7: ("CPYRAM", 5)}


def _frame_extents(solid, origin, e1, e2, d, defl: float) -> list[tuple[object, np.ndarray, np.ndarray]]:
    """(face, lowest corner, highest corner) of every face in the frame (e1, e2, d) from `origin`."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.TopLoc import TopLoc_Location

    BRepMesh_IncrementalMesh(solid, float(defl), False, 0.3, False)
    out = []
    for f in pp.faces_of(solid):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(f, loc)
        if tri is None or tri.NbNodes() == 0:
            raise ValueError("a face of the body has no triangles")
        tr = loc.Transformation()
        pts = np.array([pp._v(tri.Node(i).Transformed(tr)) for i in range(1, tri.NbNodes() + 1)]) - origin
        uvw = np.c_[pts @ e1, pts @ e2, pts @ d]
        out.append((f, uvw.min(axis=0), uvw.max(axis=0)))
    return out


def _in_the_way(face, d: np.ndarray) -> bool:
    """A face no sweep along d takes: neither flat square to d nor running along d."""
    n = pp._face_normal_samples(face)
    if not len(n):
        return False
    c = np.abs(n @ d)
    return not ((c > 1.0 - 1e-6).all() or (c < 1e-6).all())


def boxes_of(solid, pr: pp.Prism, size_mm: float, *, row_room: bool = False) -> list[tuple[np.ndarray, np.ndarray]]:
    """The boxes (lowest, highest corner in the reading's frame) round the faces in the way: one element size out,
    merged where they touch, a side near the body's end or a level moved to it - and NO SIDE THROUGH A HOLE'S RING:
    a box's side is a step line of the section the rows are laid on, right across it, so a side that would cross
    the ring room of a hole along the axis is pulled in towards its face (never nearer than CARVE_MARGIN_MIN) or
    else pushed out past the ring."""
    from meshpipeline.engines import plate_ring_grid as prg

    d, e1, e2, origin = pr.axis, pr.e1, pr.e2, pr.origin
    ext = _frame_extents(solid, origin, e1, e2, d, 0.02 * size_mm)
    b_lo = np.min([lo for _f, lo, _hi in ext], axis=0)
    b_hi = np.max([hi for _f, _lo, hi in ext], axis=0)
    m = CARVE_MARGIN * size_mm
    # [box lowest, box highest, bare lowest, bare highest]
    boxes = [[lo - m, hi + m, lo.copy(), hi.copy()] for f, lo, hi in ext if _in_the_way(f, d)]
    if not boxes:
        return []
    pad = 0.05 * size_mm + 1e-3 * float(np.linalg.norm(b_hi - b_lo))
    snap = CARVE_SNAP * size_mm
    levels = sorted(float(z) for z in pr.levels)
    rings = []                                    # (centre u, v, the half width a hole's ring and its row take)
    for h in pr.holes:
        if abs(float(h.axis @ d)) > 1.0 - 1e-6:
            q = h.centre - origin
            # (the ring's own width - or, `row_room`, a row past it too: a ring between two box sides at a corner
            # has no layout, a free one has)
            rings.append((float(q @ e1), float(q @ e2), h.radius + prg.ring_width(h.radius, size_mm)
                          + ((prg.ROW_ROOM + 0.05) * size_mm if row_room else 0.0)))

    def merged(bs: list) -> list:
        again = True
        while again:
            again = False
            for i in range(len(bs)):
                for j in range(i + 1, len(bs)):
                    # (boxes nearer than one size are one: no wall of bricks thinner than an element between them)
                    if (bs[i][0] < bs[j][1] + size_mm).all() and (bs[j][0] < bs[i][1] + size_mm).all():
                        bs[i] = [np.minimum(bs[i][0], bs[j][0]), np.maximum(bs[i][1], bs[j][1]),
                                 np.minimum(bs[i][2], bs[j][2]), np.maximum(bs[i][3], bs[j][3])]
                        del bs[j]
                        again = True
                        break
                if again:
                    break
        return bs

    least = CARVE_MARGIN_MIN * size_mm
    for _round in range(4):
        boxes = merged(boxes)
        for lo, hi, bare_lo, bare_hi in boxes:
            for k in range(2):
                for _again in range(len(rings) + 1):
                    hit = [r for r in rings if abs(lo[k] - r[k]) < r[2] - 1e-9]
                    if not hit:
                        break
                    r = hit[0]
                    lo[k] = r[k] + r[2] if r[k] + r[2] <= bare_lo[k] - least else r[k] - r[2]
                for _again in range(len(rings) + 1):
                    hit = [r for r in rings if abs(hi[k] - r[k]) < r[2] - 1e-9]
                    if not hit:
                        break
                    r = hit[0]
                    hi[k] = r[k] - r[2] if r[k] - r[2] >= bare_hi[k] + least else r[k] + r[2]
            for k in range(3):
                if lo[k] - b_lo[k] < snap:
                    lo[k] = b_lo[k] - pad
                if b_hi[k] - hi[k] < snap:
                    hi[k] = b_hi[k] + pad
            for lv in levels[1:-1]:
                if abs(lo[2] - lv) < snap:
                    lo[2] = lv
                if abs(hi[2] - lv) < snap:
                    hi[2] = lv
        if len(merged(list(boxes))) == len(boxes):
            break
    return [(np.array(lo, float), np.array(hi, float)) for lo, hi, _a, _b in boxes if (hi - lo > 1e-9).all()]


def _cut_out(solid, shapes: list):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
    from OCP.TopTools import TopTools_ListOfShape

    args, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
    args.Append(solid)
    for s in shapes:
        tools.Append(s)
    op = BRepAlgoAPI_Cut()
    op.SetArguments(args)
    op.SetTools(tools)
    op.SetRunParallel(False)
    op.Build()
    if not op.IsDone():
        raise ValueError("the boxes could not be cut out of the body")
    u = ShapeUpgrade_UnifySameDomain(op.Shape(), True, True, True)
    u.Build()
    return pp.solids_of(u.Shape())


def _state(solid, p: np.ndarray, tol: float) -> str:
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_IN, TopAbs_OUT

    s = BRepClass3d_SolidClassifier(solid, gp_Pnt(*[float(x) for x in p]), tol).State()
    return "in" if s == TopAbs_IN else "out" if s == TopAbs_OUT else "on"


def _compound(shapes: list):
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    comp, bld = TopoDS_Compound(), BRep_Builder()
    bld.MakeCompound(comp)
    for s in shapes:
        bld.Add(comp, s)
    return comp


def _skin(gmsh, solid, held, work: Path, xyz: np.ndarray, faces: list[tuple[int, ...]], size_mm: float, tol: float):
    """The triangles of the boxes' outer faces (the body's own surface inside the boxes), meshed by gmsh ON THE
    BRICKS' NODES where they meet a joint: every curve of the boxes is first split at the brick nodes that lie on
    it, and each piece between two of them takes no node of its own - so the mesher's nodes there ARE the bricks'.
    Returns (new points, triangles) with a node index under len(xyz) a brick node, the rest the new points."""
    from scipy.spatial import cKDTree

    model, occ, mesh = gmsh.model, gmsh.model.occ, gmsh.model.mesh
    vols = pf._import(gmsh, held, work)
    if not vols:
        raise ValueError("the boxes hold no solid")
    nodes = np.array(sorted({n for f in faces for n in f}), int)
    tree = cKDTree(xyz[nodes])
    edges = {(min(a, b), max(a, b)) for f in faces for a, b in zip(f, f[1:] + f[:1], strict=True)}
    cut: set[int] = set()
    for _d, c in model.getEntities(1):
        t0, t1 = (float(v[0]) for v in model.getParametrizationBounds(1, c))
        bb = np.array(model.getBoundingBox(1, c))
        near = nodes[((xyz[nodes] >= bb[:3] - 2 * tol) & (xyz[nodes] <= bb[3:] + 2 * tol)).all(axis=1)]
        if not len(near):
            continue
        t = np.array(model.getParametrization(1, c, xyz[near].ravel().tolist()), float)
        x = np.array(model.getValue(1, c, t.tolist())).reshape(-1, 3)
        ends = np.array([model.getValue(1, c, [t0]), model.getValue(1, c, [t1])])
        keep = ((np.linalg.norm(x - xyz[near], axis=1) <= tol) & (t > min(t0, t1)) & (t < max(t0, t1))
                & (np.linalg.norm(xyz[near][:, None, :] - ends[None, :, :], axis=2).min(axis=1) > 10 * tol))
        cut.update(int(n) for n in near[keep])
    if cut:
        pts = [(0, occ.addPoint(*[float(v) for v in xyz[n]])) for n in sorted(cut)]
        out, _ = occ.fragment([(3, v) for v in vols], pts)
        occ.synchronize()
        vols = [tag for d, tag in out if d == 3]
    ours: dict[int, int | None] = {}
    for _d, p in model.getEntities(0):
        dist, i = tree.query(np.array(model.getValue(0, p, [])))
        ours[int(p)] = int(nodes[i]) if dist <= tol else None
    beside: dict[int, list[tuple[int, int]]] = {}        # a corner that is no brick node -> (curve, brick node past it)
    for _d, c in model.getEntities(1):
        ends = sorted({int(p) for _dd, p in model.getBoundary([(1, c)], oriented=False, combined=False)})
        if len(ends) != 2:
            continue
        a, b = ours[ends[0]], ours[ends[1]]
        if a is not None and b is not None:
            if (min(a, b), max(a, b)) in edges:
                mesh.setTransfiniteCurve(c, 2)           # (an edge of a brick face: the bricks' two nodes, no other)
        elif (a is None) != (b is None):
            beside.setdefault(ends[0] if a is None else ends[1], []).append((int(c), a if a is not None else b))
    # a corner of the boxes' own shape ON an edge of a brick face (the seam point of a round hole's wall, between
    # two brick nodes of its rim) is no node of the joint: its two curves take no node, and it is one of the two
    onto: dict[int, int] = {}
    for p, got in beside.items():
        for i in range(len(got)):
            for j in range(i + 1, len(got)):
                a, b = got[i][1], got[j][1]
                if p not in onto and a != b and (min(a, b), max(a, b)) in edges:
                    onto[p] = a
                    mesh.setTransfiniteCurve(got[i][0], 2)
                    mesh.setTransfiniteCurve(got[j][0], 2)
    gmsh.option.setNumber("Mesh.MeshSizeMax", float(size_mm))
    gmsh.option.setNumber("Mesh.MeshSizeMin", float(size_mm) / 10)
    gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 12)
    gmsh.option.setNumber("Mesh.Algorithm", pf.TRIANGLE_PAVER)
    mesh.generate(2)
    tags, coords, _ = mesh.getNodes()
    where = {int(tg): i for i, tg in enumerate(tags)}
    coords = np.asarray(coords, float).reshape(-1, 3)
    tris = []
    for _d, s in model.getEntities(2):
        got = mesh.getElementsByType(2, s)[1]
        if not len(got):
            continue
        tri = np.asarray(got, int).reshape(-1, 3)
        p = coords[[where[int(v)] for v in tri.ravel()]].reshape(-1, 3, 3)
        k = int(np.argmax(np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)))
        # (a point of the face itself, not of a triangle's chord: on the body's skin, or inside the body - a joint)
        on = np.array(model.getValue(2, s, list(model.getParametrization(2, s, p[k].mean(axis=0).tolist()))))
        if _state(solid, on, tol) != "in":
            tris.append(tri)
    if not tris:
        raise ValueError("the boxes hold no face of the body")
    tri = np.vstack(tris)
    moved = {int(mesh.getNodes(0, p)[0][0]): n for p, n in onto.items() if len(mesh.getNodes(0, p)[0])}
    new: dict[int, int] = {}
    index: dict[int, int] = {}
    for tg in sorted({int(v) for v in tri.ravel()}):
        if tg in moved:
            index[tg] = moved[tg]
            continue
        dist, i = tree.query(coords[where[tg]])
        index[tg] = int(nodes[i]) if dist <= tol else len(xyz) + new.setdefault(tg, len(new))
    pts = np.zeros((len(new), 3))
    for tg, i in new.items():
        pts[i] = coords[where[tg]]
    out = np.array([index[int(v)] for v in tri.ravel()], int).reshape(-1, 3)
    # (a triangle that lost a corner to the node beside it is no triangle any more)
    return pts, out[(out[:, 0] != out[:, 1]) & (out[:, 1] != out[:, 2]) & (out[:, 0] != out[:, 2])]


def _closed_parts(skin: list[tuple[int, ...]], xyz: np.ndarray | None = None) -> list[list[int]]:
    """The skin's faces in closed sheets (each edge used by two faces of one sheet); raises when an edge is not."""
    by_edge: dict[tuple[int, int], list[int]] = {}
    for k, f in enumerate(skin):
        for a, b in zip(f, f[1:] + f[:1], strict=True):
            by_edge.setdefault((min(a, b), max(a, b)), []).append(k)
    odd = [(e, len(v)) for e, v in by_edge.items() if len(v) != 2]
    if odd:
        at = "" if xyz is None else "; at " + ", ".join(
            f"{np.round(xyz[a], 2).tolist()}-{np.round(xyz[b], 2).tolist()} x{n}" for (a, b), n in odd[:4])
        raise ValueError(f"the boxes' skin is not closed ({len(odd)} of {len(by_edge)} edges are not shared by two "
                         f"faces{at})")
    parent = list(range(len(skin)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for a, b in by_edge.values():
        parent[root(a)] = root(b)
    out: dict[int, list[int]] = {}
    for k in range(len(skin)):
        out.setdefault(root(k), []).append(k)
    return list(out.values())


def _fill(gmsh, pts_all: np.ndarray, skin: list[tuple[int, ...]], size_mm: float):
    """Tetrahedra, and a pyramid on every quad, inside the closed skin (triangles and quads over pts_all, given to
    the mesher as it is). Returns (new points, {kind: connectivity}) - a node index under len(pts_all) is a skin
    node, the rest the new points."""
    model, mesh = gmsh.model, gmsh.model.mesh
    used = np.array(sorted({n for f in skin for n in f}), int)
    tag = {int(n): i + 1 for i, n in enumerate(used)}
    vols = []
    for k, members in enumerate(_closed_parts(skin, pts_all)):
        s = model.addDiscreteEntity(2)
        if k == 0:
            mesh.addNodes(2, s, [tag[int(n)] for n in used], pts_all[used].ravel().tolist())
        for count, ty in ((3, 2), (4, 3)):
            conn = [tag[n] for m in members if len(skin[m]) == count for n in skin[m]]
            if conn:
                mesh.addElementsByType(s, ty, [], conn)
        vols.append(model.geo.addVolume([model.geo.addSurfaceLoop([s])]))
    model.geo.synchronize()
    gmsh.option.setNumber("Mesh.MeshSizeMax", float(size_mm))
    gmsh.option.setNumber("Mesh.MeshSizeMin", float(size_mm) / 10)
    gmsh.option.setNumber("Mesh.Algorithm3D", 1)
    mesh.generate(3)
    try:
        mesh.optimize("Relocate3D", niter=3)
    except Exception as exc:  # noqa: BLE001 - the mesh as made (the inner nodes are moved by _relax after)
        _log.debug("the mesher's own node move was not run (%s)", exc)
    tags, coords, _ = mesh.getNodes()
    where = {int(t): i for i, t in enumerate(tags)}
    coords = np.asarray(coords, float).reshape(-1, 3)
    new: dict[int, int] = {}
    blocks: dict[str, list] = {}
    for v in vols:
        types, _et, en = mesh.getElements(3, v)
        for ty, nn in zip(types, en, strict=True):
            if int(ty) not in _KINDS:
                raise ValueError(f"the boxes' mesh holds an element of type {int(ty)}")
            kind, k = _KINDS[int(ty)]
            conn = [int(used[int(t) - 1]) if int(t) <= len(used) else len(pts_all) + new.setdefault(int(t), len(new))
                    for t in nn]
            blocks.setdefault(kind, []).append(np.array(conn, int).reshape(-1, k))
    pts = np.zeros((len(new), 3))
    for t, i in new.items():
        pts[i] = coords[where[t]]
    return pts, {k: np.vstack(v) for k, v in blocks.items()}


#: the boxes' own inner nodes are moved while an element at them is worse than this (scaled Jacobian) ...
RELAX_BELOW = 0.5
#: ... in at most this many passes
RELAX_ROUNDS = 6


def _relax(xyz: np.ndarray, blocks: dict[str, np.ndarray], free_from: int) -> int:
    """The nodes the mesher put INSIDE the boxes (index free_from on; none lies on the body's skin or on a brick)
    moved to where the worst element at each is better: towards the middle of its neighbours, and a pyramid's tip
    to a fair height over its base. A move is kept only when the worst element at the node gets better, so no
    element is turned and none ends worse. Returns how many nodes moved. (The mesher's own optimizers leave a mesh
    with pyramids as it is: its tetrahedra beside the pyramids came out flat.)"""
    from meshpipeline.engines import solid_shape as ss

    kinds = [k for k in ("CTETRA", "CPYRAM") if k in blocks and len(blocks[k])]
    touch: dict[str, dict[int, list[int]]] = {k: {} for k in kinds}
    ring: dict[int, set[int]] = {}
    for k in kinds:
        for e, c in enumerate(blocks[k]):
            for n in c:
                if n >= free_from:
                    touch[k].setdefault(int(n), []).append(e)
                    ring.setdefault(int(n), set()).update(int(x) for x in c if x != n)

    def worst(n: int) -> float:
        return min(float(ss.element_measures(xyz, blocks[k][touch[k][n]], k)["scaled_jacobian"].min())
                   for k in kinds if n in touch[k])

    moved_all = 0
    for _round in range(RELAX_ROUNDS):
        moved = 0
        for n in sorted(ring):
            was = worst(n)
            if was >= RELAX_BELOW:
                continue
            keep = xyz[n].copy()
            mid = xyz[sorted(ring[n])].mean(axis=0)
            tries = [keep + s * (mid - keep) for s in (1.0, 0.5, 0.25)]
            for e in touch.get("CPYRAM", {}).get(n, []):
                c = blocks["CPYRAM"][e]
                if int(c[4]) != n:
                    continue
                base = xyz[c[:4]]
                up = np.cross(base[2] - base[0], base[3] - base[1])
                up /= max(float(np.linalg.norm(up)), 1e-30)
                if float((keep - base.mean(axis=0)) @ up) < 0:
                    up = -up
                edge = float(np.mean(np.linalg.norm(base - np.roll(base, -1, axis=0), axis=1)))
                tries += [base.mean(axis=0) + up * edge * h for h in (0.4, 0.55, 0.7)]
            best, at = was, keep
            for p in tries:
                xyz[n] = p
                w = worst(n)
                if w > best + 1e-6:
                    best, at = w, p.copy()
            xyz[n] = at
            moved += int(at is not keep)
        moved_all += moved
        if not moved:
            break
    return moved_all


def mesh_carved(solid, work: Path | str, *, size_mm: float, min_layers: int = ps.MIN_LAYERS) -> pf.Solid | None:
    """PLAN-hex16: the body as bricks in rows with tetrahedra only in a small box round each face in the way; None
    when it has no such face, or the mesh made is not the body (the caller's older mesh is made). Never raises."""
    work = Path(work)
    try:
        got = _mesh_carved(solid, work, size_mm=float(size_mm), min_layers=int(min_layers))
    except Exception as exc:  # noqa: BLE001 - never a failed body: the older bricks-and-tetrahedra mesh is made
        _log.info("small-box fallback not made (%s: %s)", type(exc).__name__, str(exc)[:200])
        got = None
        pf.gmsh_reset()
    return got


def _bricks(solid, pr: pp.Prism, boxes: list, work: Path, size_mm: float, min_layers: int, tol: float) -> tuple:
    """(boxes, nodes, {kind: bricks}, pieces not laid in rows, layout notes, what the boxes hold, its volume): the
    body with `boxes` cut out, one sweep per piece along the body's own axis. Raises when a piece is no prism or
    its sweep is not the piece."""
    d, e1, origin = pr.axis, pr.e1, pr.origin
    shapes = [pp._box(origin, d, e1, b_lo[:2], b_hi[:2], float(b_lo[2]), float(b_hi[2])) for b_lo, b_hi in boxes]
    held = [s for box in shapes for s in pp.solids_of(pp._common(solid, box))]
    if not held:
        raise ValueError("the boxes hold nothing of the body")
    xyz_l, hexa_l, penta_l, free_rows, base = [], [], [], 0, 0
    notes: list[str] = []
    for i, piece in enumerate(_cut_out(solid, shapes)):
        pr_p = pp.read(piece, axis=d)
        if not pr_p.sweepable:
            raise ValueError("a piece the boxes leave is no prism: " + "; ".join(pr_p.not_prismatic[:2]))
        flat = ps.mesh_flat(pr_p, work / f"piece{i}", size_mm=size_mm)
        sw = ps.sweep(pr_p, flat, size_mm, min_layers)
        why = ps.not_the_body(pr_p, sw)
        if why:
            raise ValueError(f"a piece the boxes leave: {why}")
        free_rows += int(not ps.laid_in_rows(flat))
        notes += [str(n)[:240] for n in flat.notes[:3]]
        xyz_l.append(sw.xyz)
        hexa_l.append(np.asarray(sw.hexa, int).reshape(-1, 8) + base)
        penta_l.append(np.asarray(sw.penta, int).reshape(-1, 6) + base)
        base += len(sw.xyz)
    xyz = np.vstack(xyz_l)
    bricks = {"CHEXA": np.vstack(hexa_l), "CPENTA": np.vstack(penta_l)}
    bricks = {k: c for k, c in bricks.items() if len(c)}
    xyz, bricks = pf._merge(xyz, bricks, tol)
    xyz, bricks = pf._squeeze(xyz, bricks)
    return boxes, xyz, bricks, free_rows, notes, held, float(sum(pp.volume(s) for s in held))


def _mesh_carved(solid, work: Path, *, size_mm: float, min_layers: int) -> pf.Solid | None:
    from meshpipeline.engines.model_deck import solid_volumes

    pr = pp.read(solid, fill_cross_holes=False)
    if len(pr.levels) < 2:
        return None
    d, e1, e2, origin = pr.axis, pr.e1, pr.e2, pr.origin
    lo, hi = pp.bbox(solid)
    tol = 1e-5 * float(np.linalg.norm(hi - lo)) + 1e-6
    cad = pp.volume(solid)
    best, last = None, None
    for row_room in (False, True):
        boxes = boxes_of(solid, pr, size_mm, row_room=row_room)
        if not boxes:
            return None
        try:
            made = _bricks(solid, pr, boxes, work / ("roomy" if row_room else "tight"), size_mm, min_layers, tol)
        except Exception as exc:  # noqa: BLE001 - the other set of boxes
            last = exc
            continue
        if best is None or made[3] < best[3]:
            best = made
        if best[3] == 0:
            break
    if best is None:
        if last is not None:
            raise last
        return None
    boxes, xyz, bricks, free_rows, notes, held, held_vol = best
    rows = free_rows == 0
    if held_vol > CARVE_MOST * cad:
        return None
    # the joints: the bricks' free faces that lie on a box's side inside the body
    b_lo = np.array([b[0] for b in boxes])
    b_hi = np.array([b[1] for b in boxes])
    faces = []
    for f in pf.free_faces(bricks):
        q = xyz[list(f)].mean(axis=0) - origin
        p = np.array([q @ e1, q @ e2, q @ d])
        inside = ((p >= b_lo - tol) & (p <= b_hi + tol)).all(axis=1)
        on_side = (np.minimum(np.abs(p - b_lo), np.abs(p - b_hi)).min(axis=1) <= tol)
        if (inside & on_side).any() and _state(solid, xyz[list(f)].mean(axis=0), tol) == "in":
            faces.append(tuple(int(n) for n in f))
    if not faces:
        raise ValueError("the hexahedra meet no box")
    gmsh = pf._gmsh_start("carved")
    try:
        on_skin, tri = _skin(gmsh, solid, _compound(held), work / "boxes", xyz, faces, size_mm, tol)
    finally:
        gmsh.clear()
    xyz = np.vstack([xyz, on_skin])
    skin = [*faces, *(tuple(int(n) for n in f) for f in tri)]
    gmsh = pf._gmsh_start("filled")
    try:
        pts, tets = _fill(gmsh, xyz, skin, size_mm)
    finally:
        gmsh.clear()
    blocks = {**bricks, **tets}
    free_from = len(xyz)
    xyz = np.vstack([xyz, pts])
    turned = pf._orient(xyz, blocks)
    relaxed = _relax(xyz, blocks, free_from)
    vols = {k: solid_volumes(xyz, c, k) for k, c in blocks.items()}
    if any((v <= 0).any() for v in vols.values()):
        raise ValueError("an element of the mesh has no volume: " + ", ".join(
            f"{int((v <= 0).sum())} of {len(v)} {k} (least {float(v.min()):.3g})" for k, v in vols.items()))
    vol = float(sum(v.sum() for v in vols.values()))
    if abs(vol / cad - 1.0) > pf.MIXED_VOLUME_TOL:
        raise ValueError(f"the mesh's volume is {100 * (vol / cad - 1.0):+.1f}% off the body's")
    free = {tuple(sorted(f)) for f in pf.free_faces(blocks)}
    if any(tuple(sorted(f)) in free for f in faces):
        raise ValueError("a hexahedron face of a joint is left free")
    n_all = sum(len(c) for c in blocks.values())
    rec = {"hexa": int(len(blocks.get("CHEXA", ()))), "penta": int(len(blocks.get("CPENTA", ()))),
           "tetra": int(len(blocks.get("CTETRA", ()))), "pyramids": int(len(blocks.get("CPYRAM", ()))),
           "hex_share": round(len(blocks.get("CHEXA", ())) / n_all, 4) if n_all else 0.0, "turned": turned,
           "mesh_volume_mm3": round(vol, 3), "cad_volume_mm3": round(cad, 3),
           "free_face_area_mm2": round(pf.free_area(xyz, blocks), 3), "cad_area_mm2": round(pp.area(solid), 3),
           "where_tets": f"{len(boxes)} small box(es) round the faces no sweep takes, one element size out; the "
                         "rest is hexahedra in rows, joined to the tetrahedra node for node by pyramids",
           "small_boxes": {"rule": RULE_CARVE, "boxes": len(boxes), "rows": bool(rows),
                           "joint_faces": len(faces), "share_of_volume": round(held_vol / cad, 4),
                           "inner_nodes_moved": int(relaxed), "pieces_not_in_rows": int(free_rows),
                           "layout_notes": notes[:6],
                           "corners": [[*map(float, origin + e1 * a[0] + e2 * a[1] + d * a[2]),
                                        *map(float, origin + e1 * b[0] + e2 * b[1] + d * b[2])]
                                       for a, b in boxes]}}
    return pf.Solid(xyz=xyz, blocks=blocks, record=rec)


__all__ = ["RULE_CARVE", "boxes_of", "mesh_carved"]
