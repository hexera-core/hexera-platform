"""CLEAN-1: the clean layout as tools on the AI shell loop's menu (`shell_region_tools.REGION_TOOLS`).

  face_rows_lattice    a WHOLE face relaid, whatever its outline: rows of cells along every edge, ONE ring round
                       each hole, a square lattice in the middle turned the way most of the face's edges run, only
                       the thin band between paved. The nodes it shares with its neighbours stay.
  area_rows_lattice    the same on the picked area only (its edge nodes stay).
  join_triangle_pairs  triangles of an area joined in pairs into quads by turning the quads between them; no node
                       moves.

What they are for: a face the first mesh paved - cells every which way, knots and triangles across open area -
that is not four-sided, so the grid tools refuse it. The AI finds such a face, picks the tool, and the loop's own
keep step (measure, then look) decides whether the result stays.

A hole is round only when the mid-surface itself says so (`_round_on_cad`): a round hole the first mesh squashed
to three or four nodes is built round again, a six-sided hole is not made round. A slot or any smooth cut-out gets
a plain row from its edge; with `slot_rings` it gets one ring of even width instead (off by default: on big windows
it measured worse than the plain row). A ring that would come within 0.3 cells of another line is not made: that
hole keeps a plain edge (two rings touching leave the mesher no room).

Every refusal says why in plain words, and leaves the mesh as it was. `shell_region_tools.apply_tool` runs these
like every other tool: its own gap, limit and frozen-node checks apply.
"""
from __future__ import annotations

import numpy as np

from meshpipeline.engines.gmsh import shell_face_lay as FL
from meshpipeline.engines.gmsh import shell_region_tools as RT

FACE_MAX = 12000         # a face with more cells than this is not relaid in one go
SQUEEZE = 0.85           # a flat stand-in may shorten no edge of the outline below this share of its length


def _flat(P3):
    """(mid, e1, e2) of the plane through the points"""
    mid = P3.mean(axis=0)
    _u, _s, vt = np.linalg.svd(P3 - mid, full_matrices=False)
    return mid, vt[0], vt[1]


def _mend(P2, nb, quads, trias, passes=8):
    """thin or folded quads opened by moving their own new points to the mean of their neighbours (edge points
    stay): (points, thin quads left), or (points, None) when a fold is left"""
    def bad():
        return [q for q in quads if FL._shape2(P2, q) < 8.0]
    worst0 = bad()
    if not worst0:
        return P2, 0
    nbr: dict[int, set[int]] = {}
    for e in list(quads) + list(trias):
        for j in range(len(e)):
            a_, b_ = e[j], e[(j + 1) % len(e)]
            nbr.setdefault(a_, set()).add(b_)
            nbr.setdefault(b_, set()).add(a_)
    P = P2.copy()
    for _ in range(passes):
        todo = {v for q in quads if FL._shape2(P, q) < 8.0 for v in q if v >= nb}
        todo |= {w for v in todo for w in nbr[v] if w >= nb}
        if not todo:
            break
        for v in sorted(todo):
            P[v] = 0.5 * P[v] + 0.5 * np.mean([P[w] for w in nbr[v]], axis=0)
    left = [FL._shape2(P, q) for q in quads]
    if min(left) < 0.0:
        if min(FL._shape2(P2, q) for q in quads) < 0.0:
            return P2, None
        P = P2
        left = [FL._shape2(P, q) for q in quads]
    return P, sum(1 for v in left if v < 8.0)


CREASE_DEG = 20.0        # two neighbouring cells turned by more than this meet on a feature line


def _one_sheet(mesh, conn, reg, seeds):
    """the area cut along the mesh's own creases (feature lines): (the piece holding most of the picked cells, how
    many cells were left out)"""
    X = mesh.xyz
    nrm = {e: RT._normal(X[conn[e]]) for e in reg}
    ee = RT._edge_elems(conn, reg)
    lim = float(np.cos(np.radians(CREASE_DEG)))
    comp, k = {}, 0
    for e0 in sorted(reg):
        if e0 in comp:
            continue
        comp[e0], todo = k, [e0]
        while todo:
            e = todo.pop()
            c = conn[e]
            for j in range(len(c)):
                a_, b_ = c[j], c[(j + 1) % len(c)]
                for o in ee[(min(a_, b_), max(a_, b_))]:
                    if o not in comp and abs(float(nrm[e] @ nrm[o])) >= lim:
                        comp[o] = k
                        todo.append(o)
        k += 1
    if k <= 1:
        return frozenset(reg), 0
    score = [0] * k
    for e, c in comp.items():
        score[c] += 1000 if e in seeds else 1
    best = int(np.argmax(score))
    piece = frozenset(e for e, c in comp.items() if c == best)
    return piece, len(reg) - len(piece)


def _in_plane(mesh, conn, reg):
    """a flat face grown to everything joined to it in its own plane (a flat sheet cut into several faces is one
    panel); a face that is not flat is returned as it is"""
    X = mesh.xyz
    ids = sorted(reg)
    if len(ids) < 3:
        return reg
    cen = np.asarray([X[conn[e]].mean(axis=0) for e in ids])
    mid, e1, e2 = _flat(cen)
    n = np.cross(e1, e2)
    n /= max(float(np.linalg.norm(n)), 1e-30)
    size = float(np.median([np.linalg.norm(X[conn[e][0]] - X[conn[e][1]]) for e in ids]))
    tol = 0.05 * size
    if float(np.abs((cen - mid) @ n).max()) > tol:
        return reg

    def flat(e):
        c = X[conn[e]]
        return bool(np.abs((c - mid) @ n).max() <= tol)

    ee = RT._edge_elems(conn)
    got, todo = set(ids), list(ids)
    while todo and len(got) <= FACE_MAX:
        e = todo.pop()
        c = conn[e]
        for k in range(len(c)):
            a_, b_ = c[k], c[(k + 1) % len(c)]
            for o in ee[(min(a_, b_), max(a_, b_))]:
                if o not in got and flat(o):
                    got.add(o)
                    todo.append(o)
    return frozenset(got)


def _own_uv(mesh, cad, conn, reg, P3):
    """the outline points in the face's own (u, v) scaled to lengths, and the way back to 3D: (points 2D, lift), or
    a string saying why that stand-in does not serve"""
    gm, model = getattr(cad, "_gmsh", None), getattr(cad, "model", None)
    if gm is None or model is None or not hasattr(cad, "faces_at"):
        return "no mid-surface to unroll it on"
    X = mesh.xyz
    fs = np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in sorted(reg)]))).ravel()
    vals, cnt = np.unique(fs, return_counts=True)
    f = int(vals[int(np.argmax(cnt))])
    if cnt.max() < 0.97 * len(fs):
        return "it lies on more than one curved face (pick one face)"
    prev = gm.model.getCurrent() if gm.model.list() else None
    gm.model.setCurrent(model)
    try:
        _xyz, uv = gm.model.getClosestPoint(2, f, np.asarray(P3, float).ravel().tolist())
        uv = np.asarray(uv, float).reshape(-1, 2)
        dd = np.asarray(gm.model.getDerivative(2, f, uv.ravel().tolist()), float).reshape(-1, 6)
    except Exception as exc:  # noqa: BLE001
        return f"its surface gives no (u, v) ({type(exc).__name__})"
    finally:
        if prev:
            gm.model.setCurrent(prev)
    su = float(np.median(np.linalg.norm(dd[:, :3], axis=1)))
    sv = float(np.median(np.linalg.norm(dd[:, 3:], axis=1)))
    U = np.c_[uv[:, 0] * su, uv[:, 1] * sv]
    back = np.asarray(_value(gm, model, f, uv), float)
    if float(np.linalg.norm(back - P3, axis=1).max()) > 0.05 * max(float(np.ptp(P3, axis=0).max()), 1e-30):
        return "its surface does not give the outline points back (a seam or a pole)"
    # (edge by edge, in outline order: neighbours in P3 are neighbours on the outline except at loop ends)
    l3 = np.linalg.norm(P3[1:] - P3[:-1], axis=1)
    l2 = np.linalg.norm(U[1:] - U[:-1], axis=1)
    ok = l3 < 4.0 * np.median(l3)
    r = l2[ok] / np.maximum(l3[ok], 1e-30)
    if float(r.min()) < 0.7 or float(r.max()) > 1.45:
        return (f"its own (u, v) stretches the outline {r.min():.2f} to {r.max():.2f} times (a dome, a cone tip or a "
                "double curve)")

    def lift(P2):
        q = np.c_[P2[:, 0] / su, P2[:, 1] / sv]
        return np.asarray(_value(gm, model, f, q), float)

    return U, lift


def _value(gm, model, f, uv):
    prev = gm.model.getCurrent() if gm.model.list() else None
    gm.model.setCurrent(model)
    try:
        return np.asarray(gm.model.getValue(2, f, np.asarray(uv, float).ravel().tolist()), float).reshape(-1, 3)
    finally:
        if prev:
            gm.model.setCurrent(prev)


def _rim(U, c, r, size):
    """a round hole's rim divided anew: an even number of points (6 at least) spaced about 0.6 of the cell size, on
    the hole's own circle, running the way the old rim ran from where it began"""
    U = np.asarray(U, float)
    n = max(6, 2 * int(round(np.pi * r / (0.6 * size))))
    n = min(n, len(U)) if len(U) >= 6 and len(U) % 2 == 0 else n
    a0 = float(np.arctan2(U[0][1] - c[1], U[0][0] - c[0]))
    turn = 1.0 if FL._area2(U) > 0 else -1.0
    th = a0 + turn * 2.0 * np.pi * np.arange(n) / n
    return c + r * np.c_[np.cos(th), np.sin(th)]


def _round_on_cad(cad, c3, r, e1, e2) -> bool:
    """is there a round hole of radius r at c3 in the mid-surface? No face holds the points at 0.6 r; some face holds
    each point at 1.3 r. (Asked of the faces themselves - their trimmed outline -, not of the surface under them.)"""
    gm, model = getattr(cad, "_gmsh", None), getattr(cad, "model", None)
    if gm is None or model is None or r <= 0.0:
        return False
    th = 2.0 * np.pi * np.arange(12) / 12.0 + 0.2
    ray = np.cos(th)[:, None] * e1 + np.sin(th)[:, None] * e2
    pin, pout = c3 + 0.92 * r * ray, c3 + 1.08 * r * ray
    pad = 0.5 * r
    faces = [f for f, bx in cad.box.items()
             if np.all(c3 >= bx[:3] - 2.0 * r - pad) and np.all(c3 <= bx[3:] + 2.0 * r + pad)]
    prev = gm.model.getCurrent() if gm.model.list() else None
    gm.model.setCurrent(model)
    try:
        def held(pts):
            n = np.zeros(len(pts), int)
            for f in faces:
                for i, p in enumerate(pts):
                    n[i] += int(gm.model.isInside(2, int(f), [float(v) for v in p]) > 0)
            return n
        n_in, n_out = held(pin), held(pout)
    except Exception:  # noqa: BLE001
        return False
    finally:
        if prev:
            gm.model.setCurrent(prev)
    return bool(np.all(n_in == 0) and np.all(n_out >= 1))


def _even_ring(U, rest, size):
    """one ring of even width round a smooth cut-out (a slot, an oval, a many-sided hole): each rim node moved
    straight out into the sheet by the same distance. -> (the rim's order run counter-clockwise, the outer points in
    that order), or None when the outline has a sharp corner, there is no room, or the outer line would cross."""
    U = np.asarray(U, float)
    n = len(U)
    if n < 5:
        return None
    order = list(range(n)) if FL._area2(U) > 0 else list(range(n))[::-1]
    V = U[order]
    d_prev, d_next = V - np.roll(V, 1, axis=0), np.roll(V, -1, axis=0) - V
    l_prev = np.maximum(np.linalg.norm(d_prev, axis=1), 1e-30)
    l_next = np.maximum(np.linalg.norm(d_next, axis=1), 1e-30)
    t1, t2 = d_prev / l_prev[:, None], d_next / l_next[:, None]
    turn = np.degrees(np.arccos(np.clip((t1 * t2).sum(axis=1), -1.0, 1.0)))
    if float(turn.max()) > 65.0:
        return None
    nrm = np.c_[t1[:, 1] + t2[:, 1], -(t1[:, 0] + t2[:, 0])]          # out of the hole, into the sheet
    ln = np.maximum(np.linalg.norm(nrm, axis=1), 1e-30)
    miter = np.ones(n)        # (the nodes sit on the true outline: straight out by d is the true offset line)
    nrm = nrm / ln[:, None]
    gap = min((float(np.min(np.linalg.norm(R_[:, None, :] - V[None, :, :], axis=2))) for R_ in rest if len(R_) <= 4000),
              default=1e30)
    d = min(max(float(np.median(l_next)), 0.6 * size), 1.0 * size, 0.4 * gap)
    if d < 0.25 * size:
        return None
    outer = V + nrm * (d * miter)[:, None]
    lo = np.linalg.norm(np.roll(outer, -1, axis=0) - outer, axis=1)
    if FL._area2(outer) <= FL._area2(V) or not FL._simple2(outer) or float((lo / l_next).min()) < 0.35:
        return None
    return order, outer


def _too_near(lines, made, size):
    """the first made ring (index in `made`) that crosses another line or comes within 0.3 cells of one; None when
    every made ring stands clear"""
    from matplotlib.path import Path as MPath

    paths = [MPath(np.vstack([U, U[:1]])) for U in lines]
    for j in made:
        for i, U in enumerate(lines):
            if i == j:
                continue
            if len(U) * len(lines[j]) <= 400000:
                d = float(np.min(np.linalg.norm(U[:, None, :] - lines[j][None, :, :], axis=2)))
                if d < 0.3 * size:
                    return j
            if paths[j].intersects_path(paths[i], filled=False):
                return j
            if i and paths[j].contains_point(U[0]) or (i and paths[i].contains_point(lines[j][0])):
                return j                                # (one hole's line inside another's)
    return None


def _circle(U):
    """the circle through the points (least squares): (centre, radius, how far the points stray from it as a share
    of the radius)"""
    U = np.asarray(U, float)
    A = np.c_[2.0 * U, np.ones(len(U))]
    sol = np.linalg.lstsq(A, (U ** 2).sum(axis=1), rcond=None)[0]
    c = sol[:2]
    r = float(np.sqrt(max(float(sol[2] + c @ c), 1e-30)))
    d = np.linalg.norm(U - c, axis=1)
    return c, r, float(np.abs(d - r).max() / r)


WHY: dict[str, int] = {}


def _no(why):
    WHY[why] = WHY.get(why, 0) + 1
    return None


def _punch(P, quads, trias, nb, c, r, size, fixed):
    """_punch1 with the smallest block that has room, then the next size up (the other parity)"""
    for b in (2, 3, 4, 5, 6):
        if 0.45 * b * size - r >= 0.4 * size:
            for b_ in (b, b + 1):
                got = _punch1(P, quads, trias, nb, c, r, size, fixed, b_)
                if got is not None:
                    return got
            return None
    return _no("hole too big for a block of 6")


def _punch1(P, quads, trias, nb, c, r, size, fixed, b):
    """a round hole (centre c, radius r) set into a block of b x b regular cells of the layout: the block's cells
    taken out, its 4b edge nodes moved onto a circle about the hole, 4b rim nodes on the hole's own circle, 4b washer
    cells between, the cells round it evened out over three rings. (points, quads), or None when there is no such
    block there (a row, a band, an edge too near) or a cell would go bad."""
    R = 0.45 * b * size
    nq: dict[int, list[int]] = {}
    for i, q in enumerate(quads):
        for v in q:
            nq.setdefault(v, []).append(i)
    tri_nodes = {v for t_ in trias for v in t_}
    if b % 2 == 0:
        ids = np.asarray(sorted(nq))
        d = np.linalg.norm(P[ids] - c, axis=1)
        v0 = int(ids[int(np.argmin(d))])
        if float(d.min()) > 0.75 * size:
            return _no("no lattice node near the hole")
        block, grow = set(nq[v0]), b // 2 - 1
        if len(block) != 4:
            return _no("the node at the hole has not four cells")
    else:
        cen = np.asarray([P[q].mean(axis=0) for q in quads])
        d = np.linalg.norm(cen - c, axis=1)
        if float(d.min()) > 0.75 * size:
            return _no("no cell at the hole")
        block, grow = {int(np.argmin(d))}, (b - 1) // 2
    for _ in range(grow):
        block = {i for v in {v for i in block for v in quads[i]} for i in nq[v]}
    if len(block) != b * b:
        return _no("no regular block of cells there")
    nodes = {v for i in block for v in quads[i]}
    if nodes & tri_nodes or nodes & fixed or any(v < nb for v in nodes):
        return _no("a triangle, an edge node or another washer in the block")
    nxt: dict[int, int] = {}
    seen: dict[tuple[int, int], list] = {}
    for i in block:
        q = quads[i]
        for j in range(4):
            a_, b_ = q[j], q[(j + 1) % 4]
            seen.setdefault((min(a_, b_), max(a_, b_)), []).append((a_, b_))
    for lst in seen.values():
        if len(lst) == 1:
            a_, b_ = lst[0]
            if a_ in nxt:
                return _no("the block's edge is not one loop")
            nxt[a_] = b_
    m = 4 * b
    if len(nxt) != m:
        return _no("the block's edge has the wrong count")
    per = [next(iter(nxt))]
    while len(per) <= m and nxt.get(per[-1]) != per[0]:
        if nxt.get(per[-1]) is None:
            return _no("the block's edge is broken")
        per.append(nxt[per[-1]])
    if len(per) != m or len(nodes - set(per)) != (b - 1) ** 2:
        return _no("the block is not regular inside")
    if float(np.linalg.norm(P[per] - c, axis=1).min()) < r + 0.05 * size:
        return _no("the hole is too near the block's edge")
    ang = np.unwrap(np.arctan2(P[per][:, 1] - c[1], P[per][:, 0] - c[0]))
    step = (1.0 if ang[-1] > ang[0] else -1.0) * 2.0 * np.pi / m
    th = float(np.mean(ang - step * np.arange(m))) + step * np.arange(m)
    ray = np.c_[np.cos(th), np.sin(th)]
    Pn = np.vstack([P, c + r * ray])
    Pn[per] = c + R * ray
    n0 = len(P)
    ring = [[per[k], per[(k + 1) % m], n0 + (k + 1) % m, n0 + k] for k in range(m)]
    q2 = [q for i, q in enumerate(quads) if i not in block] + ring
    # (the cells round the washer evened out: three rings of nodes out from the block, edge nodes and other washers
    # staying where they are)
    nbr: dict[int, set[int]] = {}
    for e in q2 + list(trias):
        for j in range(len(e)):
            a_, b_ = e[j], e[(j + 1) % len(e)]
            nbr.setdefault(a_, set()).add(b_)
            nbr.setdefault(b_, set()).add(a_)
    hold = set(per) | set(range(n0, n0 + m)) | fixed
    level, move = set(per), set()
    for _ in range(3):
        level = {w for v in level for w in nbr[v]} - hold - move
        move |= {v for v in level if v >= nb}
    for _ in range(10):
        for v in sorted(move):
            Pn[v] = 0.5 * Pn[v] + 0.5 * np.mean([Pn[w] for w in nbr[v]], axis=0)
    touched = hold | move
    if min((FL._shape2(Pn, q) for q in q2 if touched & set(q)), default=90.0) < 25.0:
        return _no("a cell would go bad")
    fixed |= set(per) | set(range(n0, n0 + m))
    return Pn, q2


def _is_free(ee, nodes) -> bool:
    return all(len(ee[(min(a, b), max(a, b))]) == 1 for a, b in zip(nodes, nodes[1:] + nodes[:1]))


def _washer(P2, rim, quads, trias, nb) -> int:
    """the one ring round a round hole made a true washer, in place: its outer nodes on one circle about the hole's
    centre, each straight out from its rim node. 1 when done; 0 when the hole is not round, the ring is not whole,
    or a cell would fold (then nothing moves)."""
    R = P2[rim]
    c = R.mean(axis=0)
    r = np.linalg.norm(R - c, axis=1)
    if len(rim) < 6 or float(r.max() - r.min()) > 0.08 * float(r.mean()):
        return 0
    rs = set(rim)
    out_of: dict[int, int] = {}
    for q in quads:
        on = [v in rs for v in q]
        if sum(on) != 2:
            if sum(on):
                return 0                     # a cell touching the rim that is not a plain ring cell
            continue
        for j in range(4):
            a_, b_ = q[j], q[(j + 1) % 4]
            if (a_ in rs) != (b_ in rs):
                ri, oi = (a_, b_) if a_ in rs else (b_, a_)
                if out_of.setdefault(ri, oi) != oi or oi < nb:
                    return 0
    if any(v in rs for t_ in trias for v in t_) or set(out_of) != rs or len(set(out_of.values())) != len(rim):
        return 0
    depth = float(np.median([np.linalg.norm(P2[o] - P2[ri]) for ri, o in out_of.items()]))
    old = {o: P2[o].copy() for o in out_of.values()}
    for ri, o in out_of.items():
        d = P2[ri] - c
        P2[o] = c + d / max(float(np.linalg.norm(d)), 1e-30) * (float(r.mean()) + depth)
    moved = set(old)
    if min((FL._shape2(P2, q) for q in quads if moved & set(q)), default=90.0) < 25.0:
        for o, p in old.items():
            P2[o] = p
        return 0
    return 1


def _lay(mesh, cad, args: dict, whole: bool):
    conn = RT._conn(mesh)
    X = mesh.xyz
    seeds: list[int] = []
    if args.get("hole"):
        rim = RT._hole_loop(mesh, args["hole"])
        if rim is None:
            return RT.ToolResult(False, mesh, note="no hole rim (free edge) runs through those nodes")
        ne = RT._node_elems(conn)
        seeds = sorted({e for v in rim for e in ne[v]})
    elif args.get("region") is not None:
        seeds = sorted(RT._ids(args["region"]))
    if not seeds:
        return RT.ToolResult(False, mesh, note="give the area, or name one hole of the face (its label)")
    if whole and cad is not None and hasattr(cad, "faces_at"):
        # (a panel may be several faces lying in one plane, meshed as one: every face holding a real share of the
        # picked cells is part of it)
        fs = np.asarray(cad.faces_at(np.asarray([X[conn[e]].mean(axis=0) for e in seeds]))).ravel()
        vals, cnt = np.unique(fs, return_counts=True)
        keep = {int(v) for v, c in zip(vals, cnt) if c >= max(3, 0.05 * len(seeds))}
        seeds = [e for e, f in zip(seeds, fs.tolist()) if int(f) in keep] or seeds
        reg = RT._face_flood(mesh, cad, seeds, limit=FACE_MAX + 1, all_faces=True)
    else:
        reg = frozenset(seeds)
    reg, left_out = _one_sheet(mesh, conn, reg, set(seeds))
    if whole:
        reg = _in_plane(mesh, conn, reg)
    if len(reg) > FACE_MAX:
        return RT.ToolResult(False, mesh, note=f"the face holds over {FACE_MAX} cells: pick an area of it")
    if len(reg) < 12:
        return RT.ToolResult(False, mesh, note="the area is too small to lay rows in (under 12 cells)")
    loops = sorted(RT._region_boundary(mesh, reg), key=lambda lp: not lp.outer)
    if not loops or not loops[0].outer:
        return RT.ToolResult(False, mesh, note="the area has no single outer edge")
    seen: set[int] = set()
    for lp in loops:
        if seen & set(lp.nodes) or len(set(lp.nodes)) != len(lp.nodes):
            return RT.ToolResult(False, mesh, note="the area touches itself at a node: pick an area in one piece")
        seen |= set(lp.nodes)
    ee = RT._edge_elems(conn)
    for lp in loops:
        if any((min(a, b), max(a, b)) not in ee for a, b in zip(lp.nodes, lp.nodes[1:] + lp.nodes[:1])):
            return RT.ToolResult(False, mesh, note="the area's edge touches itself at a node (two holes, or a hole "
                                                   "and the edge, meet at one point): pick an area clear of that")
    P3 = np.asarray([X[v] for lp in loops for v in lp.nodes], float)
    mid, e1, e2 = _flat(P3)
    all2 = np.c_[(P3 - mid) @ e1, (P3 - mid) @ e2]
    k0, loops2, l3, l2 = 0, [], [], []
    for lp in loops:
        n = len(lp.nodes)
        U3, U2 = P3[k0:k0 + n], all2[k0:k0 + n]
        l3.extend(np.linalg.norm(U3 - np.roll(U3, -1, axis=0), axis=1))
        l2.extend(np.linalg.norm(U2 - np.roll(U2, -1, axis=0), axis=1))
        loops2.append(U2)
        k0 += n
    ratio = np.asarray(l2) / np.maximum(np.asarray(l3), 1e-30)
    lift = None
    if float(ratio.min()) < SQUEEZE:
        # (the plane squeezes the outline: the face's own (u, v), scaled to lengths, when the area is on one face
        # and that stand-in keeps every outline edge near its true length)
        got_uv = _own_uv(mesh, cad, conn, reg, P3)
        if isinstance(got_uv, str):
            return RT.ToolResult(False, mesh, note=f"the area is too curved to lay flat: {got_uv}")
        all2, lift = got_uv
        k0, loops2 = 0, []
        for lp in loops:
            loops2.append(all2[k0:k0 + len(lp.nodes)])
            k0 += len(lp.nodes)
    def edge(c):
        # (a cell's edge length; a triangle's longest edge is half a quad's diagonal and is left out)
        ll = np.sort(np.linalg.norm(c - np.roll(c, -1, axis=0), axis=1))
        return float(ll[:2].mean() if len(c) == 3 else ll.mean())

    size = float(np.median([edge(X[conn[e]]) for e in reg]))
    U0 = loops2[0]
    size = max(size, float(np.median(np.linalg.norm(U0 - np.roll(U0, -1, axis=0), axis=1))))
    rows_out = int(args.get("rows", 3) or 3)
    rows = []
    for k, lp in enumerate(loops):
        if k == 0:
            rows.append(max(0, min(4, rows_out)))
            continue
        rows.append(1 if _is_free(ee, lp.nodes) else max(0, min(4, rows_out)))       # a hole: one ring
    import gmsh

    if not gmsh.isInitialized():
        gmsh.initialize(["-noenv"], readConfigFiles=False)
    terminal_was = gmsh.option.getNumber("General.Terminal")
    gmsh.option.setNumber("General.Terminal", 0)
    prev = gmsh.model.getCurrent() if gmsh.model.list() else None
    if prev is None:
        gmsh.model.add("shell_clean_tools_base")
    # (a round hole small beside the cells is left out of the layout and then set into the finished lattice: ONE
    # washer in a block of cells, its outer nodes on a circle, the lattice lines running on from them)
    circ = {}
    if lift is None and args.get("washers", True):
        for k, lp in enumerate(loops):
            if not k or len(lp.nodes) < 3 or not _is_free(ee, lp.nodes):
                continue
            c_, r_, spread = _circle(loops2[k])
            if spread >= 0.05 or r_ > 2.3 * size:
                continue
            # (a rim of 3 to 5 nodes - a hole the first mesh squashed - is a round hole only if the mid-surface
            # itself says so: nothing inside the circle, surface just outside it)
            if _round_on_cad(cad, mid + c_[0] * e1 + c_[1] * e2, r_, e1, e2):
                circ[k] = (c_, r_)
    skip, punched, passes = set(circ), 0, 0
    WHY.clear()
    try:
        while True:
            passes += 1
            use = [k for k in range(len(loops)) if k not in skip]
            # (a small round hole that could not be set into the lattice keeps a ring of its own, its free rim
            # divided anew into a few even pieces - never the many tiny cells a fine old rim would force)
            # ONE washer, made here: its outer circle reaches out until its pieces are about a cell long, and the
            # layout only sees that circle (no further ring, no fine cells to grade away from)
            lay2: list = []
            rows2: list[int] = []
            own: dict[int, tuple] = {}
            plain: dict[int, tuple] = {}
            for k in use:
                if k not in circ:
                    ring_ = None
                    # (off unless asked: on big windows the even ring measured worse than a plain row from the edge)
                    if k and rows[k] == 1 and _is_free(ee, loops[k].nodes) and args.get("slot_rings", False):
                        ring_ = _even_ring(loops2[k], [loops2[j_] for j_ in range(len(loops)) if j_ != k], size)
                    if ring_ is not None:
                        order, outer = ring_
                        plain[len(lay2)] = (loops2[k], rows[k])
                        own[len(lay2)] = (loops2[k][order], [loops[k].nodes[i] for i in order])
                        lay2.append(outer)
                        rows2.append(0)
                        continue
                    lay2.append(loops2[k])
                    rows2.append(rows[k])
                    continue
                c_, r_ = circ[k]
                rest = [loops2[j_] for j_ in range(len(loops)) if j_ != k]
                dmin = min(float(np.linalg.norm(U - c_, axis=1).min()) for U in rest)
                R_ = min(r_ + 0.7 * size, r_ + 0.4 * (dmin - r_))
                if R_ - r_ < 0.25 * size:
                    lay2.append(_rim(loops2[k], c_, r_, size))       # no room for a washer of its own: a plain rim
                    rows2.append(1)
                    continue
                n_ = max(6, 2 * int(round(np.pi * R_ / size)))
                th = 2.0 * np.pi * np.arange(n_) / n_ + float(np.arctan2(loops2[k][0][1] - c_[1],
                                                                         loops2[k][0][0] - c_[0]))
                ray = np.c_[np.cos(th), np.sin(th)]
                plain[len(lay2)] = (_rim(loops2[k], c_, r_, size), 1)
                own[len(lay2)] = (c_ + r_ * ray, None)
                lay2.append(c_ + R_ * ray)
                rows2.append(0)
            for _ in range(len(lay2)):
                j_bad = _too_near(lay2, sorted(own), size)
                if j_bad is None:
                    break
                lay2[j_bad], rows2[j_bad] = plain[j_bad]         # (a slot back to its own rim, a hole to a plain rim)
                own.pop(j_bad)
            got = FL.lay(lay2, rows2, size, lattice=bool(args.get("lattice", True)))
            if isinstance(got, str):
                if skip:
                    skip = set()
                    continue
                break
            P2, quads, trias, info = got
            nb = sum(len(U) for U in lay2)
            k0, keep_old = 0, {}
            for j, U in enumerate(lay2):                 # the washers' own cells: outer line to rim
                if j in own:
                    n_, r0 = len(U), len(P2)
                    P2 = np.vstack([P2, own[j][0]])
                    if own[j][1] is not None:            # (a rim kept node for node)
                        keep_old.update({r0 + i: v for i, v in enumerate(own[j][1])})
                    quads = list(quads) + [[k0 + i, k0 + (i + 1) % n_, r0 + (i + 1) % n_, r0 + i] for i in range(n_)]
                k0 += len(U)
            failed: list[int] = []
            fixed: set[int] = set()
            punched = 0
            for k in sorted(skip):
                res_ = _punch(P2, quads, trias, nb, circ[k][0], circ[k][1], size, fixed)
                if res_ is None:
                    failed.append(k)
                else:
                    P2, quads = res_
                    punched += 1
            if not failed:
                break
            skip = (skip - set(failed)) if passes < 4 else set()
    finally:
        gmsh.option.setNumber("General.Terminal", terminal_was)
        if prev:
            gmsh.model.setCurrent(prev)
    if isinstance(got, str):
        return RT.ToolResult(False, mesh, note=f"the area keeps its cells: {got}")
    k0, washers, old = 0, punched, []
    for j, k in enumerate(use):
        n_k = len(lay2[j])
        if j in own:
            washers += 1
        elif k and rows2[j] == 1 and _is_free(ee, loops[k].nodes):
            washers += _washer(P2, list(range(k0, k0 + n_k)), quads, trias, nb)
        old.extend([-1] * n_k if (k in circ or j in own) else loops[k].nodes)      # (-1: a node made anew)
        k0 += n_k
    n_loops = len(use)
    P2, thin = _mend(P2, nb, quads, trias)
    if thin is None:
        return RT.ToolResult(False, mesh, note="the area keeps its cells: the layout folds a cell and smoothing "
                                               "does not open it")
    made = [i for i in range(nb) if old[i] < 0] + [i for i in range(nb, len(P2)) if i not in keep_old]
    Pm = P2[made]
    new3 = lift(Pm) if lift is not None and len(Pm) else mid + Pm[:, :1] * e1 + Pm[:, 1:] * e2
    if lift is None and cad is not None and hasattr(cad, "project") and len(new3):
        new3 = np.asarray(RT._fast(cad).project(new3), float).reshape(-1, 3)
    n0 = len(X)
    at = {i: n0 + j for j, i in enumerate(made)}

    def g(i):
        return keep_old[i] if i in keep_old else (at[i] if i in at else old[i])

    q_before = sum(1 for e in reg if len(conn[e]) == 4)
    new, ids, _old = RT._rebuild(mesh, frozenset(reg), new3, [[g(i) for i in q] for q in quads],
                                 [[g(i) for i in t_] for t_ in trias])
    return RT.ToolResult(True, new, touched=ids,
                         note=f"{'the whole face' if whole else 'the area'} relaid: {info['rows']} row(s) from its "
                              f"edges, {info['lattice_cells']} square lattice cells in the middle, {len(quads)} quads "
                              f"and {len(trias)} triangles ({q_before} and {len(reg) - q_before} before), "
                              f"{n_loops - 1} inner edge(s), {washers} round hole(s) in one concentric washer, its edge nodes "
                              f"kept node for node"
                              + (f"; {left_out} cell(s) across a feature line left as they are" if left_out else "")
                              + (f"; of {len(circ)} small round hole(s) {punched} set into the lattice in {passes} "
                                 f"pass(es), size {size:.2f}" + (f" (not set: {WHY})" if WHY else "") if circ else "")
                              + (f"; {thin} thin cell(s) left (a corner under 8 degrees from flat)" if thin else ""))


def join_triangle_pairs(mesh, cad, args: dict):
    """triangle pairs of the area joined into quads by turning the quads between them: no node moves"""
    conn = RT._conn(mesh)
    X = mesh.xyz
    reg = sorted(RT._ids(args.get("region") or []))
    tri = [e for e in reg if len(conn[e]) == 3]
    if len(tri) < 2:
        return RT.ToolResult(False, mesh, note="fewer than two triangles in the area")
    ids = sorted({v for e in reg for v in conn[e]})
    P3 = np.asarray([X[v] for v in ids], float)
    mid, e1, e2 = _flat(P3)
    n = np.cross(e1, e2)
    if float(np.abs((P3 - mid) @ n).max()) > 0.35 * float(np.ptp(P3, axis=0).max()):
        return RT.ToolResult(False, mesh, note="the area bends too much to judge the new quads flat: pick a smaller area")
    P2 = dict(zip(ids, np.c_[(P3 - mid) @ e1, (P3 - mid) @ e2]))
    reach = max(1, min(12, int(args.get("reach", 8) or 8)))
    q2, t2 = FL.pair_trias(P2, [list(conn[e]) for e in reg if len(conn[e]) == 4], [list(conn[e]) for e in tri],
                           reach=reach)
    if len(t2) >= len(tri):
        return RT.ToolResult(False, mesh, note=f"no pair of the {len(tri)} triangles can be joined within {reach} "
                                               "cells without a badly shaped quad")
    new, new_ids, _old = RT._rebuild(mesh, frozenset(reg), np.zeros((0, 3)), [list(map(int, q)) for q in q2],
                                     [list(map(int, t_)) for t_ in t2])
    return RT.ToolResult(True, new, touched=new_ids,
                         note=f"{(len(tri) - len(t2)) // 2} triangle pair(s) joined into quads: {len(t2)} triangles "
                              f"left of {len(tri)}, no node moved")


def face_rows_lattice(mesh, cad, args: dict):
    """the whole face the area (or the named hole) lies on, relaid"""
    return _lay(mesh, cad, args, True)


def area_rows_lattice(mesh, cad, args: dict):
    """the picked area only, relaid"""
    return _lay(mesh, cad, args, False)
