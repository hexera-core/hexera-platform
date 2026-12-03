# Responsibility: HOW CLEAN A SHELL MESH LOOKS (SHMESH-113), measured on the mesh itself so the result can say it:
# the share of inside nodes that are irregular (not on exactly four quads - an engineer's mapped mesh has almost
# none), the quad share, each round hole (diameter, elements round it, the count the hole rule asks, whether a ring of
# quads hugs it), each bend (radius, angle, element rows across it) and the faces only one row of elements wide.
# Boundaries: pure numpy on a ShellMesh (engines/shell_mesh.py); reads and writes nothing; never raises (a measure it
# cannot take is left out). Deterministic.
# Collaborates with: engines/gmsh/shell_adapter.py (puts it in quality["clean"]).
from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

#: SHMESH-112: the elements round a round hole: pi * d / h, at least HOLE_FLOOR (bolt-size holes), HOLE_FLOOR_SMALL
#: for a hole under SMALL_HOLE of the size (8 round a bolt hole keeps its circle within 8% of its area and its
#: stress peak within a few percent; 6 for pin holes much smaller than the elements)
HOLE_FLOOR = 8
HOLE_FLOOR_SMALL = 6
SMALL_HOLE = 0.6
#: a free loop is a round hole when its points lie within HOLE_ROUND of one radius and its area is near the circle's
HOLE_ROUND = 0.12
#: the most holes and bends listed one by one
LIST_MAX = 40
#: a face is a bend when its normals turn at least BEND_MIN_DEG about one axis, and its arc is short beside its length
BEND_MIN_DEG = 15.0
#: SHMESH-112: rows across a bend: at least BEND_ROWS_MIN, one more for each BEND_DEG_PER_ROW past the first, at most
#: BEND_ROWS_MAX
BEND_ROWS_MIN = 2
BEND_DEG_PER_ROW = 45.0
BEND_ROWS_MAX = 3


def hole_rule(d_mm: float, h_mm: float) -> int:
    """SHMESH-112: the elements round a round hole of diameter d_mm among elements of h_mm."""
    floor = HOLE_FLOOR_SMALL if d_mm < SMALL_HOLE * h_mm else HOLE_FLOOR
    return max(floor, int(round(math.pi * d_mm / max(h_mm, 1e-9))))


def bend_rule(angle_deg: float) -> int:
    """SHMESH-112: the rows across a bend that turns angle_deg."""
    return int(min(BEND_ROWS_MAX, max(BEND_ROWS_MIN, 1 + math.ceil((angle_deg - BEND_DEG_PER_ROW) / BEND_DEG_PER_ROW))))


def _circle(P: np.ndarray):
    c0 = P.mean(axis=0)
    _u, _s, vt = np.linalg.svd(P - c0, full_matrices=False)
    e1, e2 = vt[0], vt[1]
    xy = np.column_stack([(P - c0) @ e1, (P - c0) @ e2])
    A = np.column_stack([2 * xy, np.ones(len(xy))])
    sol, *_r = np.linalg.lstsq(A, (xy ** 2).sum(axis=1), rcond=None)
    cen = c0 + sol[0] * e1 + sol[1] * e2
    rad = np.linalg.norm(P - cen, axis=1)
    r = float(rad.mean())
    xy_c = np.column_stack([(P - cen) @ e1, (P - cen) @ e2])
    area = 0.5 * abs(float(np.dot(xy_c[:, 0], np.roll(xy_c[:, 1], -1)) - np.dot(xy_c[:, 1], np.roll(xy_c[:, 0], -1))))
    return cen, r, float(np.abs(rad - r).max() / max(r, 1e-12)), area


def measure(mesh, size_mm: float | None = None) -> dict:
    """SHMESH-113: the clean measures of `mesh` (module notes). `size_mm`: the user's global size (else the mesh's
    median edge) for the hole rule."""
    try:
        return _measure(mesh, size_mm)
    except Exception as exc:  # noqa: BLE001 - a measure is never worth the mesh
        return {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}


def _measure(mesh, size_mm: float | None) -> dict:
    xyz = np.asarray(mesh.xyz, dtype=float)
    Q = np.asarray(mesh.quads, dtype=np.int64).reshape(-1, 4)
    T = np.asarray(mesh.trias, dtype=np.int64).reshape(-1, 3)
    E = len(Q) + len(T)
    if not E:
        return {}
    grp_names = list(mesh.mid)
    gid = {g: i for i, g in enumerate(sorted(set(grp_names)))}
    grp = np.array([gid[g] for g in grp_names], dtype=np.int64)
    # edges: (a, b, element)
    eq = np.stack([Q, np.roll(Q, -1, axis=1)], axis=2).reshape(-1, 2)
    et = np.stack([T, np.roll(T, -1, axis=1)], axis=2).reshape(-1, 2)
    ed = np.vstack([eq, et])
    el = np.concatenate([np.repeat(np.arange(len(Q)), 4), len(Q) + np.repeat(np.arange(len(T)), 3)])
    key = np.sort(ed, axis=1)
    uk, inv, cnt = np.unique(key, axis=0, return_inverse=True, return_counts=True)
    inv = inv.ravel()
    free = uk[cnt == 1]
    free_nodes = np.zeros(len(xyz), dtype=bool)
    free_nodes[free.ravel()] = True
    # CAD face borders: an edge whose elements lie in two faces
    g_min = np.full(len(uk), np.iinfo(np.int64).max)
    g_max = np.full(len(uk), -1)
    np.minimum.at(g_min, inv, grp[el])
    np.maximum.at(g_max, inv, grp[el])
    border = free_nodes.copy()
    border[uk[g_min != g_max].ravel()] = True
    nq = np.bincount(Q.ravel(), minlength=len(xyz))
    nt = np.bincount(T.ravel(), minlength=len(xyz))
    used = (nq + nt) > 0
    regular = (nq == 4) & (nt == 0)
    inside = used & ~free_nodes
    inner = used & ~border
    lens = np.linalg.norm(xyz[uk[:, 0]] - xyz[uk[:, 1]], axis=1)
    h_med = float(np.median(lens)) if len(lens) else 0.0
    h = float(size_mm) if size_mm else h_med
    out: dict = {
        "rule": "SHMESH-113", "elements": int(E), "quad_share": round(len(Q) / E, 4),
        "irregular_share": round(float((inside & ~regular).sum()) / max(int(inside.sum()), 1), 4),
        "irregular_share_in_faces": round(float((inner & ~regular).sum()) / max(int(inner.sum()), 1), 4),
        "median_edge_mm": round(h_med, 3),
    }
    # round holes: free loops
    nb: dict[int, list[int]] = defaultdict(list)
    for a, b in free.tolist():
        nb[a].append(b)
        nb[b].append(a)
    seen: set[int] = set()
    bb = float(np.linalg.norm(np.ptp(xyz, axis=0)))
    node_el: dict[int, list[int]] = defaultdict(list)
    holes = []
    loops = []
    for s in sorted(nb):
        if s in seen or len(nb[s]) != 2:
            continue
        loop, prev, cur, ok = [s], -1, s, True
        seen.add(s)
        while True:
            nxt = [w for w in nb[cur] if w != prev]
            if not nxt or len(nb[cur]) != 2:
                ok = False
                break
            prev, cur = cur, nxt[0]
            if cur == s:
                break
            if cur in seen:
                ok = False
                break
            seen.add(cur)
            loop.append(cur)
        if ok and len(loop) >= 3:
            loops.append(loop)
    if loops:
        for e, conn in enumerate(Q.tolist()):
            for v in conn:
                node_el[v].append(e)
        for e, conn in enumerate(T.tolist()):
            for v in conn:
                node_el[v].append(len(Q) + e)
    elems = Q.tolist() + T.tolist()
    for loop in loops:
        P = xyz[loop]
        cen, r, dev, area = _circle(P)
        n_ = len(loop)
        if dev > HOLE_ROUND or r > 0.45 * bb or area < 0.85 * 0.5 * n_ * r * r * math.sin(2 * math.pi / n_):
            continue
        ls = set(loop)
        ring = {e for v in loop for e in node_el[v] if sum(1 for w in elems[e] if w in ls) >= 2}
        # (a hole has the mesh outside its circle; an outer edge that happens to be round has it inside)
        if not ring or float(np.mean([np.linalg.norm(xyz[elems[e]].mean(axis=0) - cen) for e in ring])) <= r:
            continue
        outer = [w for e in ring for w in elems[e] if w not in ls]
        ring_q = all(len(elems[e]) == 4 for e in ring)
        spread = 1.0
        if outer:
            ro = np.linalg.norm(xyz[outer] - cen, axis=1)
            spread = float(ro.std() / max(float(ro.mean()), 1e-12))
        d = 2 * r
        holes.append({"d_mm": round(d, 2), "around": n_, "rule_around": hole_rule(d, h),
                      "washer": bool(ring_q and len(ring) == n_ and spread < 0.06)})
    out["holes"] = {"count": len(holes), "washers": sum(1 for x in holes if x["washer"]),
                    "under_rule": sum(1 for x in holes if x["around"] < x["rule_around"]),
                    "list": sorted(holes, key=lambda x: x["d_mm"])[:LIST_MAX]}
    # bends and one-row faces, face by face
    bends = []
    one_row = 0
    allE = np.vstack([Q, np.column_stack([T, np.full(len(T), -1)])]) if len(T) else Q
    for g in range(len(gid)):
        es = np.flatnonzero(grp == g)
        rows_e = allE[es]
        nodes = np.unique(rows_e[rows_e >= 0])
        if len(es) >= 3 and not (~border[nodes]).any():
            one_row += 1
        P0 = xyz[np.where(rows_e[:, 3:4] >= 0, rows_e[:, [0, 1, 2, 3]], rows_e[:, [0, 1, 2, 0]])]
        nrm = np.cross(P0[:, 2] - P0[:, 0], P0[:, 3] - P0[:, 1])
        ln = np.linalg.norm(nrm, axis=1)
        keep = ln > 0
        if keep.sum() < 3:
            continue
        N = nrm[keep] / ln[keep, None]
        _u, _s, vt = np.linalg.svd(N, full_matrices=False)
        ax = vt[2]
        if float(np.percentile(np.abs(N @ ax), 95)) > 0.15:
            continue
        # (the normals must turn: a flat face's all point one way)
        turn = np.unwrap(np.sort(np.arctan2(N @ vt[1], N @ vt[0])))
        if float(turn.max() - turn.min()) < math.radians(BEND_MIN_DEG):
            continue
        e1 = vt[0]
        e2 = np.cross(ax, e1)
        Pn = xyz[nodes]
        Q2 = np.column_stack([Pn @ e1, Pn @ e2])
        A = np.column_stack([2 * Q2, np.ones(len(Q2))])
        sol, *_r = np.linalg.lstsq(A, (Q2 ** 2).sum(axis=1), rcond=None)
        r = float(math.sqrt(max(float(sol[2] + sol[0] ** 2 + sol[1] ** 2), 0.0)))
        th = np.arctan2(Q2[:, 1] - sol[1], Q2[:, 0] - sol[0])
        th_u = np.unwrap(np.sort(th))
        span = float(min(th_u.max() - th_u.min(), 2 * math.pi))
        length = float(np.ptp(Pn @ ax))
        if span < math.radians(BEND_MIN_DEG) or r * span > 0.6 * max(length, 1e-9) or r > 50 * max(h, 1e-9):
            continue
        at = {int(v): i for i, v in enumerate(nodes)}
        ext = []
        for row in rows_e:
            t_ = np.unwrap(th[[at[int(v)] for v in row if v >= 0]])
            x_ = float(t_.max() - t_.min())
            if x_ > 1e-6:
                ext.append(x_)
        rows = span / max(float(np.median(ext)) if ext else span, 1e-9)
        ang = math.degrees(span)
        bends.append({"r_mm": round(r, 2), "angle_deg": round(ang, 1), "rows": round(rows, 1),
                      "rule_rows": bend_rule(ang)})
    out["bends"] = {"count": len(bends), "under_rule": sum(1 for b in bends if round(b["rows"]) < b["rule_rows"]),
                    "list": sorted(bends, key=lambda b: b["rows"])[:LIST_MAX]}
    out["one_row_faces"] = int(one_row)
    out["faces"] = len(gid)
    return out


__all__ = ["measure", "hole_rule", "bend_rule"]
