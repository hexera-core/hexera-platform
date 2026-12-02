# Responsibility: PLAN-cfd-11, the wall guard: after the body-fitted wall is meshed on the CAD faces, find the faces whose triangles came out far over the size asked at their spot (or as long slivers) and mesh them again with their coarse curves cut at that size; the record counts it.
# Owns: the size asked at a point as gmsh's own sizing reads it (the background field, the curvature points, the wall cell's cap), the over-size test, the re-mesh rounds and the `wall_guard` record.
# Boundaries: reads the sizing gmsh was given - never decides sizes of its own (plan.py, edge_sizing.py do); works on the live gmsh model the surface stage meshed (bodyfit_mesh._mesh_wall calls it).
# Collaborates with: engines/bodyfit/bodyfit_mesh.py (the wall stage), engines/bodyfit/edge_sizing.py (the fields it reads, untouched).
from __future__ import annotations

import logging
import math
import re
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

RULE = "PLAN-cfd-11"
#: a triangle is over when its longest edge is past GUARD_BIG times the size asked at its spot, or a sliver: its
#: longest edge past GUARD_SLIVER_LONG times the size asked and GUARD_SLIVER times its height. The size asked is never
#: taken over the wall cell, so no triangle past GUARD_BIG wall cells is ever let by. The 6-blade impeller of 1 Dec
#: (hub and blades separate solids, fused here): 181 triangles up to 65 mm long (wall cell 5.47 mm), 3.2% of the
#: wall, fanned across the hub between the blade roots. A narrow strip meshed at the asked size along it is never
#: flagged (its triangles are short).
GUARD_BIG = 2.0
GUARD_SLIVER = 10.0
GUARD_SLIVER_LONG = 1.5
#: the re-mesh rounds at most (each: the coarse curves round the faces still over cut at the size asked along them)
GUARD_ROUNDS = 2
#: the points a curve is sampled at to read the size asked along it, per wall cell of its length (bounded)
CURVE_SAMPLES_PER_H = 2.0
CURVE_SAMPLES_MAX = 2000


# #
# the size asked at a point, as gmsh's sizing reads it


def _nodes(gmsh) -> np.ndarray:
    tags, xyz, _p = gmsh.model.mesh.getNodes()
    X = np.zeros((int(tags.max()) + 1 if len(tags) else 1, 3))
    X[np.asarray(tags, dtype=np.int64)] = np.asarray(xyz, float).reshape(-1, 3)
    return X


def _entity_points(gmsh, dim: int, tags) -> np.ndarray:
    """The mesh nodes on the listed entities (their boundaries included)."""
    out = []
    for t in tags:
        try:
            _n, xyz, _p = gmsh.model.mesh.getNodes(dim, int(t), includeBoundary=True)
        except Exception:  # noqa: BLE001 - an entity gone from the model reads nothing
            logger.debug("wall guard: no nodes on (%d, %s)", dim, t, exc_info=True)
            continue
        if len(xyz):
            out.append(np.asarray(xyz, float).reshape(-1, 3))
    return np.vstack(out) if out else np.zeros((0, 3))


def _field_refs(gmsh, fid: int) -> list[int]:
    ftype = gmsh.model.mesh.field.getType(fid)
    refs: list[int] = []
    if ftype in ("Min", "Max"):
        refs += [int(v) for v in gmsh.model.mesh.field.getNumbers(fid, "FieldsList")]
    elif ftype == "Threshold":
        refs.append(int(gmsh.model.mesh.field.getNumber(fid, "InField")))
    elif ftype == "MathEval":
        refs += [int(v) for v in re.findall(r"F(\d+)", gmsh.model.mesh.field.getString(fid, "F"))]
    return refs


def background_field(gmsh) -> int | None:
    """The field gmsh sizes the mesh by: the last added of those no other field reads (setAsBackgroundMesh is given
    the field that gathers the others). None when there are none."""
    try:
        ids = [int(f) for f in gmsh.model.mesh.field.list()]
    except Exception:  # noqa: BLE001 - no fields: the size options alone
        return None
    if not ids:
        return None
    used = set()
    for f in ids:
        try:
            used.update(_field_refs(gmsh, f))
        except Exception:  # noqa: BLE001 - a field not read is not a reference
            logger.debug("wall guard: field %s not read", f, exc_info=True)
            continue
    roots = [f for f in ids if f not in used]
    return max(roots) if roots else max(ids)


def eval_field(gmsh, fid: int, X: np.ndarray, memo: dict | None = None) -> np.ndarray:
    """gmsh field `fid` at the points X (model units), for the kinds the body-fitted route builds (Distance, Threshold,
    MathEval, Box, Min, Max). A kind it does not read asks for nothing there (inf). `memo` holds the fields read on
    these same points only."""
    memo = {} if memo is None else memo
    if fid in memo:
        return memo[fid]
    F = gmsh.model.mesh.field
    ftype = F.getType(fid)
    n = len(X)
    out = np.full(n, np.inf)
    if ftype == "Distance":
        from scipy.spatial import cKDTree
        pts = [_entity_points(gmsh, 0, F.getNumbers(fid, "PointsList")),
               _entity_points(gmsh, 1, F.getNumbers(fid, "CurvesList")),
               _entity_points(gmsh, 2, F.getNumbers(fid, "SurfacesList"))]
        P = np.vstack([p for p in pts if len(p)]) if any(len(p) for p in pts) else np.zeros((0, 3))
        if len(P):
            out = cKDTree(P).query(X)[0]
    elif ftype == "Threshold":
        d = eval_field(gmsh, int(F.getNumber(fid, "InField")), X, memo)
        smin, smax = F.getNumber(fid, "SizeMin"), F.getNumber(fid, "SizeMax")
        dmin, dmax = F.getNumber(fid, "DistMin"), F.getNumber(fid, "DistMax")
        t = np.clip((d - dmin) / max(dmax - dmin, 1e-300), 0.0, 1.0)
        out = smin + t * (smax - smin)
        try:
            if F.getNumber(fid, "StopAtDistMax"):
                out = np.where(d > dmax, np.inf, out)
        except Exception:  # noqa: BLE001 - an older gmsh without the option
            pass
    elif ftype in ("Min", "Max"):
        subs = [eval_field(gmsh, int(v), X, memo) for v in F.getNumbers(fid, "FieldsList")]
        if subs:
            out = np.minimum.reduce(subs) if ftype == "Min" else np.maximum.reduce(subs)
    elif ftype == "MathEval":
        expr = F.getString(fid, "F").replace("^", "**")
        names: dict[str, Any] = {f"F{k}": eval_field(gmsh, int(k), X, memo) for k in set(re.findall(r"F(\d+)", expr))}
        names.update(x=X[:, 0], y=X[:, 1], z=X[:, 2], min=np.minimum, max=np.maximum, sqrt=np.sqrt, abs=np.abs,
                     exp=np.exp, log=np.log, sin=np.sin, cos=np.cos, Fabs=np.abs, Sqrt=np.sqrt)
        try:
            val = eval(expr, {"__builtins__": {}}, names)  # noqa: S307 - gmsh's own expression, set by this route
            out = np.broadcast_to(np.asarray(val, float), (n,)).copy()
        except Exception:  # noqa: BLE001 - an expression not read asks for nothing here
            out = np.full(n, np.inf)
    elif ftype == "Box":
        lo = np.array([F.getNumber(fid, k) for k in ("XMin", "YMin", "ZMin")])
        hi = np.array([F.getNumber(fid, k) for k in ("XMax", "YMax", "ZMax")])
        vin, vout = F.getNumber(fid, "VIn"), F.getNumber(fid, "VOut")
        thick = F.getNumber(fid, "Thickness")
        d = np.linalg.norm(np.maximum(np.maximum(lo - X, X - hi), 0.0), axis=1)
        out = np.where(d <= 0.0, vin, vout)
        if thick > 0:
            t = np.clip(d / thick, 0.0, 1.0)
            out = np.where(d > 0.0, vin + t * (vout - vin), out)
    memo[fid] = out
    return out


def curvature_size(gmsh, face: int, node_tags: np.ndarray) -> dict[int, float]:
    """{node: the size gmsh's curvature points ask there} on the face's own (interior) nodes: a full turn over
    Mesh.MeshSizeFromCurvature triangles. Empty when it is off or cannot be read."""
    npts = float(gmsh.option.getNumber("Mesh.MeshSizeFromCurvature"))
    if npts <= 0:
        return {}
    try:
        tags, _xyz, uv = gmsh.model.mesh.getNodes(2, int(face), includeBoundary=False, returnParametricCoord=True)
        if not len(tags):
            return {}
        k = np.abs(np.asarray(gmsh.model.getCurvature(2, int(face), uv), float))
    except Exception:  # noqa: BLE001 - a face without a parametrisation asks nothing by curvature
        return {}
    size = np.where(k > 1e-12, 2.0 * math.pi / (npts * np.maximum(k, 1e-300)), np.inf)
    want = set(np.asarray(node_tags, dtype=np.int64).tolist())
    return {int(t): float(s) for t, s in zip(np.asarray(tags, dtype=np.int64), size, strict=True) if int(t) in want}


def asked_sizes(gmsh, X: np.ndarray, h: float) -> np.ndarray:
    """The size asked at the points X: the background field, between Mesh.MeshSizeMin and the wall cell `h` (the wall
    cell caps the wall: MeshSizeMax there)."""
    fid = background_field(gmsh)
    s = np.full(len(X), float(h))
    if fid is not None and len(X):
        s = np.minimum(s, eval_field(gmsh, fid, np.asarray(X, float), {}))
    lo = float(gmsh.option.getNumber("Mesh.MeshSizeMin"))
    return np.clip(s, lo if lo > 0 else 0.0, float(h))


# #
# the test and the remedy


def over_triangles(X: np.ndarray, T: np.ndarray, asked) -> np.ndarray:
    """PLAN-cfd-11: which triangles (rows of T into X) are far over the size asked (`asked`: one number, or one per
    triangle) or long slivers."""
    T = np.asarray(T, dtype=np.int64)
    if not len(T):
        return np.zeros(0, bool)
    P3 = X[T]
    e = np.stack([np.linalg.norm(P3[:, 1] - P3[:, 0], axis=1), np.linalg.norm(P3[:, 2] - P3[:, 1], axis=1),
                  np.linalg.norm(P3[:, 0] - P3[:, 2], axis=1)], axis=1)
    L = e.max(axis=1)
    area = 0.5 * np.linalg.norm(np.cross(P3[:, 1] - P3[:, 0], P3[:, 2] - P3[:, 0]), axis=1)
    height = 2.0 * area / np.maximum(L, 1e-300)
    a = np.broadcast_to(np.asarray(asked, float), L.shape)
    return (L > GUARD_BIG * a) | ((L > GUARD_SLIVER_LONG * a) & (L > GUARD_SLIVER * height))


def triangle_asked(gmsh, face: int, T: np.ndarray, at_node: np.ndarray) -> np.ndarray:
    """The size asked over each triangle of a face (`at_node`: the field's size at every node): the largest asked at
    its three corners (lenient where the size grades across it), the curvature's on the face's own nodes included."""
    nodes = np.unique(T)
    s = at_node[nodes]
    curv = curvature_size(gmsh, face, nodes)
    if curv:
        c = np.array([curv.get(int(t), np.inf) for t in nodes])
        lo = float(gmsh.option.getNumber("Mesh.MeshSizeMin"))
        s = np.minimum(s, np.maximum(c, lo))
    at = np.full(int(nodes.max()) + 1, np.inf)
    at[nodes] = s
    return at[T].max(axis=1)


def over_faces(gmsh, wall: list[int] | None, h: float, worst: list | None = None
               ) -> tuple[dict[int, int], int, float, float]:
    """({face: triangles over}, triangles over, their area, the wall's area) on the 2D mesh of `wall` (None: every
    surface), each triangle judged against the size asked at its spot. `worst`, when given, gets the largest longest
    edge over the size asked (and that edge and size, model units)."""
    X = _nodes(gmsh)
    faces = [s for _, s in gmsh.model.getEntities(2)] if wall is None else list(wall)
    tris = {}
    for s in faces:
        T = np.asarray(gmsh.model.mesh.getElementsByType(2, s)[1], dtype=np.int64).reshape(-1, 3)
        if len(T):
            tris[s] = T
    out: dict[int, int] = {}
    n_bad, a_bad, a_all = 0, 0.0, 0.0
    if not tris:
        return out, 0, 0.0, 0.0
    # the field read once, on every node of the wall
    used = np.unique(np.concatenate([T.ravel() for T in tris.values()]))
    at_node = np.full(len(X), np.inf)
    at_node[used] = asked_sizes(gmsh, X[used], h)
    for s, T in tris.items():
        P3 = X[T]
        a = 0.5 * np.linalg.norm(np.cross(P3[:, 1] - P3[:, 0], P3[:, 2] - P3[:, 0]), axis=1)
        a_all += float(a.sum())
        asked = triangle_asked(gmsh, s, T, at_node)
        m = over_triangles(X, T, asked)
        if worst is not None and m.any():
            L = np.max(np.linalg.norm(P3 - np.roll(P3, 1, axis=1), axis=2), axis=1)
            r = L / np.maximum(asked, 1e-300)
            k = int(np.argmax(np.where(m, r, -1.0)))
            if not worst or r[k] > worst[0]:
                worst[:] = [float(r[k]), float(L[k]), float(asked[k]), int(s)]
        if m.any():
            out[s] = int(m.sum())
            n_bad += int(m.sum())
            a_bad += float(a[m].sum())
    return out, n_bad, a_bad, a_all


def coarse_curves(gmsh, faces, h: float) -> dict[int, int]:
    """The curves round `faces` with a segment past GUARD_SLIVER_LONG times the size asked along them: {curve: the
    nodes it is cut into at the smallest size asked along it}."""
    out: dict[int, int] = {}
    X = _nodes(gmsh)
    rows = []
    for s in faces:
        for _d, c in gmsh.model.getBoundary([(2, s)], oriented=False, combined=False):
            c = abs(int(c))
            if c in out:
                continue
            seg = np.asarray(gmsh.model.mesh.getElementsByType(1, c)[1], dtype=np.int64).reshape(-1, 2)
            if not len(seg):
                continue
            lens = np.linalg.norm(X[seg[:, 0]] - X[seg[:, 1]], axis=1)
            length = float(lens.sum())
            try:
                length = max(length, float(gmsh.model.occ.getMass(1, c)))
            except Exception:  # noqa: BLE001 - not an OCC curve: its meshed length
                pass
            k = int(min(CURVE_SAMPLES_MAX, max(3, math.ceil(CURVE_SAMPLES_PER_H * length / h) + 1)))
            try:
                lo_u, hi_u = gmsh.model.getParametrizationBounds(1, c)
                u = np.linspace(float(lo_u[0]), float(hi_u[0]), k)
                P = np.asarray(gmsh.model.getValue(1, c, u), float).reshape(-1, 3)
            except Exception:  # noqa: BLE001 - no parametrisation: the segment ends
                P = X[np.unique(seg)]
            rows.append((c, float(lens.max()), length, P))
            out[c] = 0
    if not rows:
        return {}
    # the field read once, on every sample of every curve
    need_at = asked_sizes(gmsh, np.vstack([r[3] for r in rows]), h)
    cuts = np.cumsum([0] + [len(r[3]) for r in rows])
    res: dict[int, int] = {}
    for i, (c, longest, length, _P) in enumerate(rows):
        need = float(need_at[cuts[i]:cuts[i + 1]].min())
        if longest > GUARD_SLIVER_LONG * need:
            res[c] = int(math.ceil(length / need)) + 1
    return res


def guard_wall(gmsh, spec: dict, rec: dict, wall: list[int] | None, generate, *, unit: float = 1000.0) -> None:
    """PLAN-cfd-11 on the 2D mesh just made (`wall`: the wall's faces, None = every surface; `generate` meshes it again
    from the fixed seed; `unit` model units per metre): the faces with triangles over the size asked at their spot are
    meshed again with the coarse curves round them cut at the size asked along them, at most GUARD_ROUNDS times. A
    round that leaves more triangles over than it found, or stops the mesher, is undone. The record (`wall_guard`)
    counts the faces, triangles and area over before and after."""
    import time
    t0 = time.monotonic()
    h = float(spec["wall_m"]) * unit
    worst: list = []
    bad, n0, a0, area = over_faces(gmsh, wall, h, worst)
    out: dict = {"rule": RULE, "faces_over": len(bad), "triangles_over": n0,
                 "area_over_pct": round(100.0 * a0 / area, 3) if area > 0 else 0.0}
    rec["wall_guard"] = out
    if worst:
        out["worst"] = {"over_asked": round(worst[0], 2), "edge_mm": round(worst[1] * 1000.0 / unit, 4),
                        "asked_mm": round(worst[2] * 1000.0 / unit, 4), "face": worst[3]}
    if not bad:
        out["seconds"] = round(time.monotonic() - t0, 1)
        return
    out["faces_over_ids"] = sorted(bad)[:20]
    try:
        out["face_kinds"] = sorted({gmsh.model.getType(2, s) for s in bad})
    except Exception:  # noqa: BLE001 - the kinds are for the record only
        pass
    seeded: dict[int, int] = {}
    left, n_left, a_left = bad, n0, a0
    rounds = []
    for _r in range(GUARD_ROUNDS):
        cut = {c: k for c, k in coarse_curves(gmsh, left, h).items() if seeded.get(c, 0) < k}
        if not cut:
            break
        for c, k in cut.items():
            gmsh.model.mesh.setTransfiniteCurve(c, int(k))
        gmsh.model.mesh.clear()
        failed = ""
        try:
            generate()
            now, n_now, a_now, _all = over_faces(gmsh, wall, h)
        except Exception as exc:  # noqa: BLE001 - a remedy that stops the 2D mesher is undone below
            now, n_now, a_now, failed = left, n_left + 1, a_left, str(exc)[:160]
        row: dict = {"curves_cut": len(cut), "triangles_over": n_now}
        if failed:
            row["stopped"] = failed
        rounds.append(row)
        if n_now > n_left or failed:
            # never hand on a wall worse than before: this round's cuts undone, the wall meshed again
            for c in cut:
                if c in seeded:
                    gmsh.model.mesh.setTransfiniteCurve(c, int(seeded[c]))
                else:
                    gmsh.model.mesh.removeConstraints([(1, c)])
            gmsh.model.mesh.clear()
            generate()
            row["undone"] = True
            break
        seeded.update(cut)
        left, n_left, a_left = now, n_now, a_now
        if not left:
            break
    out.update(rounds=rounds, curves_cut=len(seeded), faces_left=len(left), triangles_over_after=n_left,
               area_over_after_pct=round(100.0 * a_left / area, 3) if area > 0 else 0.0,
               seconds=round(time.monotonic() - t0, 1))


__all__ = ["GUARD_BIG", "GUARD_SLIVER", "GUARD_SLIVER_LONG", "RULE", "asked_sizes", "background_field", "coarse_curves",
           "eval_field", "guard_wall", "over_faces", "over_triangles"]
